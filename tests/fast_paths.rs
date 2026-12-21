//! An agent sends a long log followed by a protected excerpt. Tiny pushes
//! bypass block skipping and serve as a streaming reference for both indices.
use std::sync::Arc;
use streamredact::{CodeIndex, Hit, Policy, RenameIndex};

const SOURCE: &[u8] = b"def estimate_quota(units): return units * 137 + 1234567";

fn check(index: &CodeIndex, renamed: &Arc<RenameIndex>, data: &[u8], cut: usize) {
    let scan = |chunk: usize| {
        let mut a = index.scan();
        let mut b = renamed.scan();
        for slice in [&data[..cut], &data[cut..]] {
            for part in slice.chunks(chunk) {
                a.push(part);
                b.push(part);
            }
        }
        (a.finish(), b.finish())
    };
    assert_eq!(scan(data.len()), scan(127), "cut {cut}");
}

#[test]
fn matches_at_both_edges_survive_acceleration() {
    let exact = CodeIndex::compile(&[SOURCE], 48).unwrap();
    let renamed = Arc::new(RenameIndex::compile(&[SOURCE], 12).unwrap());
    for text in [SOURCE, b"def f(arg): return arg * 137 + 1234567"] {
        for fill in [
            b"Logs OK. ".as_slice(),
            b"a x b + y ",
            b" \t\r\n",
            b"!",
            b"z",
        ] {
            let padding = fill.repeat(1024);
            let data = [&padding[..], b"\n", text, b"\n", &padding].concat();
            for offset in 0..=text.len() {
                check(&exact, &renamed, &data, padding.len() + 1 + offset);
            }
        }
    }
    let mut data = b"def estimate_quota(units): return units".to_vec();
    let cut = data.len();
    data.extend(vec![b' '; 65536]);
    data.extend_from_slice(b" * 137 + 1234567");
    check(&exact, &renamed, &data, cut);
    let mut scan = renamed.scan();
    for part in data.chunks(4096) {
        scan.push(part);
    }
    assert_eq!(
        scan.finish(),
        Some(Hit {
            rule: 0,
            start: 0,
            end: data.len()
        })
    );
}

#[test]
fn disjoint_sources_and_pair_collisions_use_verified_matches() {
    let a = b"abcabcabcabcabcabcabcabcabcabcab";
    let b = b"01234567890123456789012345678901";
    let index = CodeIndex::compile(&[a, b], 32).unwrap();
    // Some byte pairs collide in the compact table. Never authorize a hit
    // based on the pair table or skip a possible match after a long prefix.
    for pad in [
        b"a!".as_slice(),
        b"a\x22\t",
        b"0123456789!",
        b" \t\x0b\n",
        b"\xff\x00",
    ] {
        let prefix = pad.repeat(1024);
        for (rule, needle) in [a, b].into_iter().enumerate() {
            let mut data = prefix.clone();
            data.extend_from_slice(needle);
            data.extend_from_slice(&prefix);
            for cut in prefix.len()..=prefix.len() + needle.len() {
                let mut scan = index.scan();
                scan.push(&data[..cut]);
                scan.push(&data[cut..]);
                assert_eq!(
                    scan.finish(),
                    Some(Hit {
                        rule,
                        start: prefix.len(),
                        end: prefix.len() + needle.len()
                    })
                );
            }
        }
    }
}

#[test]
fn small_policies_match_the_independent_regex_path() {
    for patterns in [
        &[r"\babc-[0-9]{3}\b", r"4[0-9]{15}", r"aa[0-9]{1}"][..],
        &[r"abc-[0-9]{3}", r"ABC-[0-9]{3}"],
        &[r"(?-i:ABC)-[0-9]{3}", r"X(?:yz|ab)[0-9]{3}"],
        &[],
    ] {
        let pairs = [("account", "transfer", 4)];
        let fast = Policy::compile(patterns, &pairs).unwrap();
        let reference = Policy::compile_reference(patterns, &pairs).unwrap();
        for text in [
            "aBc-123!",
            "ABC-1234",
            "DEMO-12345x aa7",
            "TRANSFER -> ACCOUNT",
            "account+TRANSFER",
            "Xab123",
            "4111111111111111",
        ] {
            for start in [256, 16376, 16384, 65530] {
                let mut input = vec![b' '; start];
                input.extend_from_slice(text.as_bytes());
                let run = |p: &Policy| {
                    let mut scan = p.scan();
                    for part in input.chunks(2047) {
                        scan.push(part);
                    }
                    scan.finish()
                };
                assert_eq!(run(&fast), run(&reference), "{text} at {start}");
            }
        }
    }
}

#[test]
fn invalid_checksum_cannot_hide_a_later_match_or_same_start_rule() {
    for (suffix, rule, delta) in [
        (b"4111111111111111".as_slice(), 1, 0),
        (b"demo-123456", 0, 0),
        (b"x transfer - account", 2, 2),
    ] {
        let policy = Policy::compile_with_luhn(
            &["DEMO-[0-9]{6}", "4[0-9]{15}"],
            &[("account", "transfer", 4)],
            &[1],
        )
        .unwrap();
        let mut data = b"4111111111111119 ".repeat(2048);
        let offset = data.len();
        data.extend_from_slice(suffix);
        let mut s = policy.scan();
        s.push(&data);
        assert_eq!(
            s.finish(),
            Some(Hit {
                rule,
                start: offset + delta,
                end: data.len()
            })
        );
    }
    let p = Policy::compile_with_luhn(&["4[0-9]{15}", "411[0-9]{2}"], &[], &[0]).unwrap();
    let mut s = p.scan();
    s.push(&[b' '; 512]);
    s.push(b"4111111111111119");
    assert_eq!(
        s.finish(),
        Some(Hit {
            rule: 1,
            start: 512,
            end: 517
        })
    );
}

#[test]
fn mixed_files_keep_the_first_match_after_arbitrary_reads() {
    let files: Vec<_> = (0..16).map(|i| format!(
        "def reserve_{i}(units, available, pending): reserve = max(pending + {}, units * {})\n return min(available - reserve, units + {})\n",
        i+101, i+3, i+800
    )).collect();
    let bytes: Vec<_> = files.iter().map(|s| s.as_bytes()).collect();
    let index = CodeIndex::compile(&bytes, 64).unwrap();
    let names = Arc::new(RenameIndex::compile(&bytes, 24).unwrap());
    for (i, text) in files.iter().enumerate() {
        for excerpt in [
            text.clone(),
            text.replace("units", "quantity")
                .replace("reserve", "quota"),
        ] {
            let start = 16380 + i * 73;
            let mut input = b"log entry / test_case passed.\n".repeat(1024);
            input.truncate(start);
            input.push(b'\n');
            input.extend_from_slice(excerpt.as_bytes());
            input.extend(b" next task ".repeat(2048));
            for split in [0, 31, 75, excerpt.len()] {
                check(&index, &names, &input, start + 1 + split);
            }
            let mut scan = names.scan();
            for part in input.chunks(4096) {
                scan.push(part);
            }
            assert!(scan.finish().is_some());
        }
    }
}

#[test]
fn borrowed_fields_match_streams_at_window_edges() {
    let policy = Policy::compile_with_luhn(
        &[r"\bID-[0-9]{4,8}\b", r"4[0-9]{15}", r"ab.{0,22}z", "ab"],
        &[("account", "transfer", 4)],
        &[1],
    )
    .unwrap();
    for offset in [0, 1, 255, 256, 16350, 16383, 16384, 32767, 65535] {
        for tail in [
            "",
            " ID-12345678",
            "ID-12345678!",
            " 4111111111111119 4111111111111111",
            "abcz",
            " account -> transfer",
        ] {
            let input = format!("{}{tail}", "x".repeat(offset));
            let mut scan = policy.scan();
            for chunk in input.as_bytes().chunks(253) {
                scan.push(chunk);
            }
            assert_eq!(policy.first_match(input.as_bytes()), scan.finish());
        }
    }
}
