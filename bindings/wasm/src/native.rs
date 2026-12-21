//! Private static ABI for the Go host. One opaque handle per pooled worker.
//! The host serializes every operation on a handle, including destruction.
//! Borrowed input is valid only for the call and is never retained.
mod json;
use super::{CAP, Field, MAX_FIELD, Rules};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::{ptr, slice, sync::Arc};

#[cfg(panic = "abort")]
compile_error!("native bindings require panic=unwind (use --profile native)");

struct Worker {
    rules: Arc<Rules>,
    field: Option<Field>,
}

impl Worker {
    fn allocate(rules: Arc<Rules>) -> *mut Self {
        Box::into_raw(Box::new(Self { rules, field: None }))
    }
}

#[repr(C)]
#[derive(Default)]
struct Verdict {
    status: i32,
    family: u32,
    rule: u32,
    start: u32,
    end: u32,
}

// Return no pointer on a rejected configuration or panic. Go validates the
// lengths first, and the ABI repeats these checks before constructing slices.
#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_new(data: *const u8, len: usize) -> *mut Worker {
    if data.is_null() || !(1..=CAP).contains(&len) {
        return ptr::null_mut();
    }
    catch_unwind(|| {
        // SAFETY: cgo lends a readable, nonempty policy for this call.
        Rules::compile(unsafe { slice::from_raw_parts(data, len) })
            .map(|rules| Worker::allocate(Arc::new(rules)))
            .unwrap_or(ptr::null_mut())
    })
    .unwrap_or(ptr::null_mut())
}

#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_clone(handle: *const Worker) -> *mut Worker {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: the first worker is still exclusively held during startup.
        unsafe { handle.as_ref() }
            .map(|w| Worker::allocate(Arc::clone(&w.rules)))
            .unwrap_or(ptr::null_mut())
    }))
    .unwrap_or(ptr::null_mut())
}

#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_begin(handle: *mut Worker) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: the Go worker holds the handle lock for the entire call.
        let Some(w) = (unsafe { handle.as_mut() }) else {
            return -1;
        };
        if w.field.take().is_some() {
            return -1;
        }
        w.field = Some(w.rules.begin());
        0
    }))
    .unwrap_or(-1)
}

#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_push(handle: *mut Worker, data: *const u8, len: usize) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: the host serializes access, including cancellation and free.
        let Some(w) = (unsafe { handle.as_mut() }) else {
            return -1;
        };
        let Some(field) = w.field.as_mut() else {
            return -1;
        };
        if data.is_null() || !(1..=CAP).contains(&len) || len > MAX_FIELD - field.len {
            w.field = None;
            return -1;
        }
        // SAFETY: Go lends len bytes without pointers, and Rust's scanners
        // copy any retained overlap before returning to Go.
        field.push(unsafe { slice::from_raw_parts(data, len) });
        0
    }))
    .unwrap_or(-1)
}

fn verdict(f: impl FnOnce() -> Result<Option<(u32, super::Hit)>, ()>) -> Verdict {
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(None)) => Verdict::default(),
        Ok(Ok(Some((family, hit)))) => Verdict {
            status: 1,
            family,
            rule: hit.rule as u32,
            start: hit.start as u32,
            end: hit.end as u32,
        },
        _ => Verdict {
            status: -1,
            ..Default::default()
        },
    }
}

#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_finish(handle: *mut Worker) -> Verdict {
    verdict(|| {
        // SAFETY: exclusive live handle. Taking the field consumes it once.
        Ok(unsafe { handle.as_mut() }
            .ok_or(())?
            .field
            .take()
            .ok_or(())?
            .finish())
    })
}

/// Inspect one complete field without staging a partial stream.
#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_field(handle: *const Worker, data: *const u8, len: usize) -> Verdict {
    // Retain the original short-call bound even for existing native hosts.
    if len > CAP {
        return Verdict {
            status: -1,
            ..Default::default()
        };
    }
    // SAFETY: same exclusive handle and readable storage as the short call.
    unsafe { sdlp_v1_complete(handle, data, len) }
}

/// Borrow a bounded field when the caller needs no cancellation checkpoints.
#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_complete(
    handle: *const Worker,
    data: *const u8,
    len: usize,
) -> Verdict {
    verdict(|| {
        // SAFETY: Go holds the worker lock and lends the bytes only for this call.
        let w = unsafe { handle.as_ref() }.ok_or(())?;
        if w.field.is_some() || len > MAX_FIELD || (len != 0 && data.is_null()) {
            return Err(());
        }
        let bytes = if len == 0 {
            &[][..]
        } else {
            unsafe { slice::from_raw_parts(data, len) }
        };
        if w.rules.exact.is_none() && w.rules.renamed.is_none() {
            return Ok(w.rules.patterns.first_match(bytes).map(|hit| (0, hit)));
        }
        // Keep cross-family priority and the incremental code matchers.
        let mut field = w.rules.begin();
        for block in bytes.chunks(CAP) {
            field.push(block);
        }
        Ok(field.finish())
    })
}

#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_reset(handle: *mut Worker) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: cancellation owns the unfinished field until reset.
        if let Some(w) = unsafe { handle.as_mut() } {
            w.field = None;
        }
    }));
}

#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_free(handle: *mut Worker) {
    if !handle.is_null() {
        let _ = catch_unwind(AssertUnwindSafe(|| {
            // SAFETY: Go frees each Box exactly once and clears its pointer.
            drop(unsafe { Box::from_raw(handle) });
        }));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn presets_expand_after_operator_rules_and_keep_operator_luhn_indices() {
        let check = |config: &[u8], input: &[u8]| -> i32 {
            // SAFETY: one owner per handle, freed once, inputs are live slices.
            unsafe {
                let w = sdlp_v1_new(config.as_ptr(), config.len());
                if w.is_null() {
                    return -2;
                }
                assert_eq!(sdlp_v1_begin(w), 0);
                assert_eq!(sdlp_v1_push(w, input.as_ptr(), input.len()), 0);
                let verdict = sdlp_v1_finish(w);
                sdlp_v1_free(w);
                verdict.status
            }
        };
        let presets = br#"{"dlp_presets":["secrets","pii-kr"]}"#;
        // Assembled so that repository credential scanners do not flag the fixture.
        assert_eq!(
            check(presets, concat!("key AKIA", "Q7ZK3M2PLX4WN8RT").as_bytes()),
            1
        );
        assert_eq!(check(presets, b"card 4111 1111 1111 1111"), 1);
        assert_eq!(check(presets, b"card 4111 1111 1111 1112"), 0);
        assert_eq!(check(presets, b"plain text"), 0);
        let mixed = br#"{"dlp_patterns":["4[0-9]{15}"],"dlp_luhn":[0],"dlp_presets":["secrets"]}"#;
        assert_eq!(check(mixed, b"4111111111111112"), 0);
        assert_eq!(check(mixed, b"4111111111111111"), 1);
        assert_eq!(check(br#"{"dlp_presets":["unknown"]}"#, b"x"), -2);
        assert_eq!(
            check(
                br#"{"dlp_patterns":["x"],"dlp_luhn":[1],"dlp_presets":["pii-kr"]}"#,
                b"x"
            ),
            -2
        );
    }

    #[test]
    fn workers_share_only_immutable_policy_and_reject_invalid_transitions() {
        // Calls on one handle are exclusive but can move between OS threads.
        fn send<T: Send>() {}
        send::<Worker>();
        let config = br#"{"dlp_patterns":["DEMO-[0-9]{6}"]}"#;
        let input = b"DEMO-123456";
        // SAFETY: each live allocation has a single owner here. Never pass
        // invalid storage as a readable input or access a freed handle.
        unsafe {
            assert!(sdlp_v1_new(ptr::null(), 0).is_null());
            let a = sdlp_v1_new(config.as_ptr(), config.len());
            assert!(!a.is_null());
            let b = sdlp_v1_clone(a);
            assert!(!b.is_null());
            assert_eq!(sdlp_v1_field(a, ptr::null(), 0).status, 0);
            assert_eq!(sdlp_v1_field(a, ptr::null(), 1).status, -1);
            let mut long = vec![b'x'; CAP + 16];
            long[CAP - 5..CAP + 6].copy_from_slice(input);
            let hit = sdlp_v1_complete(a, long.as_ptr(), long.len());
            assert_eq!(
                (hit.status, hit.start, hit.end),
                (1, CAP as u32 - 5, CAP as u32 + 6)
            );
            assert_eq!(
                sdlp_v1_complete(a, input.as_ptr(), MAX_FIELD + 1).status,
                -1
            );
            assert_eq!(sdlp_v1_complete(a, ptr::null(), 1).status, -1);
            assert_eq!(sdlp_v1_field(a, input.as_ptr(), CAP + 1).status, -1);
            assert_eq!(sdlp_v1_field(a, input.as_ptr(), input.len()).status, 1);
            assert_eq!(sdlp_v1_finish(a).status, -1);
            assert_eq!(sdlp_v1_push(a, input.as_ptr(), input.len()), -1);
            assert_eq!(sdlp_v1_begin(a), 0);
            assert_eq!(sdlp_v1_begin(a), -1);
            assert_eq!(sdlp_v1_finish(a).status, -1);
            assert_eq!(sdlp_v1_begin(a), 0);
            assert_eq!(sdlp_v1_push(a, ptr::null(), 1), -1);
            assert_eq!(sdlp_v1_finish(a).status, -1);
            assert_eq!(sdlp_v1_begin(a), 0);
            assert_eq!(sdlp_v1_push(a, input.as_ptr(), 5), 0);
            assert_eq!(sdlp_v1_field(a, input.as_ptr(), input.len()).status, -1);
            sdlp_v1_free(a);
            assert_eq!(sdlp_v1_begin(b), 0);
            assert_eq!(sdlp_v1_push(b, input[5..].as_ptr(), 6), 0);
            assert_eq!(sdlp_v1_finish(b).status, 0);
            assert_eq!(sdlp_v1_begin(b), 0);
            assert_eq!(sdlp_v1_push(b, input.as_ptr(), input.len()), 0);
            let v = sdlp_v1_finish(b);
            assert_eq!(
                (v.status, v.family, v.rule, v.start, v.end),
                (1, 0, 0, 0, 11)
            );
            sdlp_v1_free(b);
        }
    }
}
