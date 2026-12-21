//! Synchronous JSON adapter for Go. The opaque integer is a runtime/cgo.Handle.
use super::{CAP, Worker};
use serde::Deserialize;
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::slice;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Options {
    paths: Vec<String>,
    replacement: String,
    when: Option<(String, String, usize)>,
}

type Callback = unsafe extern "C" fn(usize, *mut u8, usize, i32) -> isize;
struct Bridge(usize, Callback);
impl Bridge {
    fn transfer(&self, ptr: *mut u8, len: usize, write: bool) -> io::Result<usize> {
        // SAFETY: callback consumes this slice synchronously. The Go writer
        // borrows read-only bytes. Only the reader may modify its buffer.
        let n = unsafe { (self.1)(self.0, ptr, len, i32::from(write)) };
        if n < 0 || n as usize > len {
            return Err(io::Error::other("Go stream failed"));
        }
        Ok(n as usize)
    }
}
impl Read for Bridge {
    fn read(&mut self, b: &mut [u8]) -> io::Result<usize> {
        self.transfer(b.as_mut_ptr(), b.len(), false)
    }
}
impl Write for Bridge {
    fn write(&mut self, b: &[u8]) -> io::Result<usize> {
        self.transfer(b.as_ptr().cast_mut(), b.len(), true)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[repr(C)]
struct Report {
    status: i32,
    fields: u64,
    replacements: u64,
}

#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_json(
    worker: *const Worker,
    ptr: *const u8,
    len: usize,
    handle: usize,
    cb: Callback,
) -> Report {
    let fail = |status| Report {
        status,
        fields: 0,
        replacements: 0,
    };
    let result = catch_unwind(AssertUnwindSafe(|| {
        if ptr.is_null() || !(1..=CAP).contains(&len) {
            return None;
        }
        // SAFETY: Go owns this clone and lends the config bytes for this call.
        let worker = unsafe { worker.as_ref() }?;
        if worker.rules.exact.is_some() || worker.rules.renamed.is_some() {
            return None;
        }
        let options: Options =
            serde_json::from_slice(unsafe { slice::from_raw_parts(ptr, len) }).ok()?;
        let paths: Vec<_> = options.paths.iter().map(String::as_str).collect();
        let mut plan = worker
            .rules
            .patterns
            .json_paths(&paths, &options.replacement)
            .ok()?;
        if let Some((key, val, cap)) = options.when {
            plan = plan.when_sibling_eq(&key, &val, cap).ok()?;
        }
        let mut source = BufReader::new(Bridge(handle, cb));
        let mut sink = BufWriter::new(Bridge(handle, cb));
        let result = plan
            .redact_json_stream(&mut source, &mut sink)
            .and_then(|report| {
                sink.flush()?;
                Ok(report)
            });
        // No implicit flush or retry on failure.
        let _ = sink.into_parts();
        let report = result.ok()?;
        Some(Report {
            status: 0,
            fields: report.fields,
            replacements: report.replacements,
        })
    }));
    match result {
        Ok(Some(report)) => report,
        Ok(None) => fail(1),
        Err(_) => fail(2),
    }
}

/// Replace matches in one already decoded field. Input stays borrowed only
/// for this call. The bridge copies output into a private, bounded Go buffer.
#[unsafe(no_mangle)]
unsafe extern "C" fn sdlp_v1_mask_text(
    worker: *const Worker,
    ptr: *const u8,
    len: usize,
    handle: usize,
    cb: Callback,
) -> Report {
    let result = catch_unwind(AssertUnwindSafe(|| {
        if len > super::MAX_FIELD || (len > 0 && ptr.is_null()) {
            return None;
        }
        // SAFETY: Go lends an exclusive clone and immutable string data.
        let worker = unsafe { worker.as_ref() }?;
        if worker.rules.exact.is_some() || worker.rules.renamed.is_some() {
            return None;
        }
        let input = if len == 0 {
            &[][..]
        } else {
            unsafe { slice::from_raw_parts(ptr, len) }
        };
        let policy = &worker.rules.patterns;
        if policy.first_match(input).is_none() {
            return Some(0);
        }
        // Keep small marker writes batched. Large unchanged spans may pass
        // straight through to the synchronous Go callback during this loan.
        let mut sink = BufWriter::with_capacity(CAP, Bridge(handle, cb));
        let count = policy
            .replace_field(input, b"[REDACTED]", &mut sink)
            .and_then(|n| sink.flush().map(|()| n));
        let _ = sink.into_parts();
        count.ok().filter(|n| *n > 0)
    }));
    match result {
        Ok(Some(replacements)) => Report {
            status: 0,
            fields: 1,
            replacements,
        },
        Ok(None) => Report {
            status: 1,
            fields: 0,
            replacements: 0,
        },
        Err(_) => Report {
            status: 2,
            fields: 0,
            replacements: 0,
        },
    }
}
