//! A caller forwards a log without releasing any part of a matched span.
use regex::bytes::RegexBuilder;
use std::io::{self, Write};
use streamredact::Policy;

fn run(policy: &Policy, parts: &[&[u8]]) -> Vec<u8> {
    let mut out = vec![];
    let mut r = policy.redactor();
    for part in parts {
        r.push(part, &mut out).unwrap();
        assert!(r.retained_bytes() <= 1025);
    }
    r.finish(&mut out).unwrap();
    out
}

fn check(policy: &Policy, data: &[u8], expected: &[u8]) {
    for cut in 0..=data.len() {
        assert_eq!(
            run(policy, &[&data[..cut], b"", &data[cut..]]),
            expected,
            "cut={cut}"
        );
    }
    assert_eq!(run(policy, &data.chunks(1).collect::<Vec<_>>()), expected);
}

#[test]
fn forwards_before_eof_and_never_writes_a_partial_match() {
    let p = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[]).unwrap();
    let mut redactor = p.redactor();
    let mut out = vec![];
    redactor
        .push(b"the build log is ready. DEMO-", &mut out)
        .unwrap();
    assert!(!out.is_empty());
    assert!(b"the build log is ready. ".starts_with(&out));
    redactor.push(b"123456", &mut out).unwrap();
    assert!(b"the build log is ready. ".starts_with(&out));
    redactor.push(b"! done", &mut out).unwrap();
    redactor.finish(&mut out).unwrap();
    assert_eq!(out, b"the build log is ready. ! done");
    check(
        &p,
        b"DEMO-123456 demo-123456X, DEMO-123456",
        b" demo-123456X, ",
    );
    check(&p, b"xDEMO-123456", b"xDEMO-123456");
    check(&p, b"", b"");
}

#[test]
fn removes_the_union_on_the_original_field() {
    for p in [Policy::compile, Policy::compile_reference] {
        let policy = p(&["ab", "abcd", "cde", "ef", "aba", "xx"], &[]).unwrap();
        check(&policy, b"1ABCdef 2ababa 3xxxx", b"1 2 3");
        // Removing xx joins two bytes. Newly formed strings are not input matches.
        check(&policy, b"axxb", b"ab");
        let policy = p(&[r"\bzip\b", r"\Bfoo", r"X{1,7}", r"\xff\x00"], &[]).unwrap();
        check(
            &policy,
            b"zip zipx!afoo xxxxxxxx \xff\x00\x01",
            b" zip!a  \x01",
        );
    }
    check(&Policy::compile(&[], &[]).unwrap(), b"plain", b"plain");
    check(
        &Policy::compile(&["wide"], &[("buy", "sell", 3)]).unwrap(),
        b"buy / sell -> wide",
        b" -> ",
    );
    let p = Policy::compile_with_luhn(&[r"\b[0-9]{16}\b", "1234"], &[], &[0]).unwrap();
    check(
        &p,
        b"4111111111111111 / 4111111111111112 / 1234",
        b" / 4111111111111112 / ",
    );
}

#[test]
fn failed_writes_are_terminal() {
    struct Broken;
    impl Write for Broken {
        fn write(&mut self, _: &[u8]) -> io::Result<usize> {
            Err(io::ErrorKind::BrokenPipe.into())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let p = Policy::compile(&["private"], &[]).unwrap();
    let mut r = p.redactor();
    let err = r.push(b"ordinary log text", &mut Broken).unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::BrokenPipe);
    let mut out = vec![];
    assert!(r.push(b"another message", &mut out).is_err());
    assert!(r.finish(&mut out).is_err());
    assert!(out.is_empty());
}

// Independent oracle: try each original byte position with every regex.
fn oracle(patterns: &[&str], bytes: &[u8]) -> Vec<u8> {
    let mut drop = vec![false; bytes.len()];
    for pattern in patterns {
        let re = RegexBuilder::new(pattern)
            .unicode(false)
            .case_insensitive(true)
            .build()
            .unwrap();
        let mut at = 0;
        while let Some(m) = re.find_at(bytes, at) {
            drop[m.range()].fill(true);
            at = m.start() + 1;
        }
    }
    bytes
        .iter()
        .zip(drop)
        .filter_map(|(&b, d)| (!d).then_some(b))
        .collect()
}

#[test]
fn randomized_partitions_match_independent_whole_field_oracle() {
    let mut state = 17839u64;
    let mut random = || {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        state as usize
    };
    for rules in [
        &["abc", "bc", "a", "aaaa", "cab"][..],
        &[r"\bID0-[0-9]{2}\b", r"\bID1-[0-9]{2}\b"],
        &[
            r"\babc\B",
            r"a.{1,4}b",
            r"b(?:a|c){1,4}",
            "c",
            r"a[bc]{1,5}\b",
        ],
        &[r"\x00", r"\xff", r"(?-i:AA)", r"\B[a-z]{1,3}\b"],
        &[r"a.{0,1022}b"],
    ] {
        let p = Policy::compile(rules, &[]).unwrap();
        let fragments: &[&[u8]] = &[
            b"abc",
            b"bc",
            b"ID0-42",
            b" ID1-16 ",
            b"a",
            b"b",
            b"c",
            b"AA",
            b"\xff\x00",
            b" ",
            b"\n",
            b" !",
        ];
        let bytes: Vec<u8> = (0..750)
            .flat_map(|_| fragments[random() % fragments.len()].iter().copied())
            .collect();
        let expected = oracle(rules, &bytes);
        for max in [1, 2, 5, 9, 16, 128, 1025, 65536] {
            let mut r = p.redactor();
            let mut out = vec![];
            let mut left = &bytes[..];
            while !left.is_empty() {
                let n = left.len().min(1 + random() % max);
                r.push(&left[..n], &mut out).unwrap();
                assert!(expected.starts_with(&out));
                assert!(r.retained_bytes() <= 1025);
                left = &left[n..];
            }
            r.finish(&mut out).unwrap();
            assert_eq!(out, expected, "rules {rules:?} max {max}");
        }
    }
}

#[test]
fn fixed_and_general_paths_agree_at_every_byte_boundary() {
    // Include mixed case, adjacent identifiers, word assertions, embedded
    // punctuation, invalid UTF-8, overlapping markers, variable-width
    // expressions and lookalikes that must not take the packed path.
    let cases: &[(&[&str], &[u8])] = &[
        (&["@a@", "@b@"], b"ordinary @a@b@ \x80 selected @A@@B@ end"),
        (&["a#a", "b#b"], b"a#a#a#a b#b#b#a"),
        (&["#"], b"#\x00#### a#b#"),
        (&["U1/", "V2/"], b"L U1/V2/ v2/ V1/ U1/"),
        (&["\x01", "@@"], b"@@@x\x01x"),
        (&["a1!", "11!"], b"a1! 11! A1! x!"),
        (&["x.{1,3}!", "z#."], b"x123! z#x! z#a x!!"),
        (
            &[r"\bid1-[0-9]{2}\b", r"\bid2-[0-9]{2}\b"],
            b"ID1-12 id1-12x xID2-34 id2-00",
        ),
        (&[r"\bID-[0-9]{1,5}\b"], b"ID-1 ID-12 ID-1234567 ID-0"),
        (
            &[r"\bID-[0-9]{3}\b", r"\bID-[0-9]{5}\b"],
            b"ID-123 ID-12345 ID-0000",
        ),
        (&[r"\Bq!|AB", r"\x21x{1,3}"], b"q! bq! AB !xxx"),
        (
            &[r"(?-i:HEAD)-[0-9]", r"(?i:tail)-[a-z]"],
            b"HEAD-5 head-5 TAIL-X",
        ),
        (&[r"q[0-9]@x", r"abc@x"], b"q0@x abc@x q1@X"),
        (&[r"@\w{1,3}\b", r"@x"], b"@xyz1 @xyz @x @x0 @xy"),
        (&[r"aa@a|q", r"a@b"], b"aa@a q aa@b"),
    ];
    for &(rules, data) in cases {
        let expected = oracle(rules, data);
        let p = Policy::compile(rules, &[]).unwrap();
        check(&p, data, &expected);
        for a in 0..=data.len() {
            for b in a..=data.len() {
                let mut out = Vec::new();
                let mut r = p.redactor();
                for part in [&data[..a], &data[a..b], &data[b..]] {
                    r.push(part, &mut out).unwrap();
                    assert!(expected.starts_with(&out), "{rules:?} at {a}, {b}");
                }
                r.finish(&mut out).unwrap();
                assert_eq!(out, expected, "{rules:?} at {a}, {b}");
            }
        }
    }
}

#[test]
fn wide_rules_and_large_fields_hold_only_bounded_state() {
    let p = Policy::compile(&[r"a.{1022}z"], &[]).unwrap();
    let mut data = vec![b'a'; 1023];
    data.push(b'z');
    let mut r = p.redactor();
    let mut out = Vec::new();
    for part in data.chunks(7) {
        r.push(part, &mut out).unwrap();
        assert!(out.is_empty());
    }
    r.finish(&mut out).unwrap();
    assert!(out.is_empty());

    let p = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[]).unwrap();
    let mut r = p.redactor();
    let mut out = Vec::with_capacity(8192);
    let line = b"DEMO-123456 log record\n".repeat(256);
    let expected = b" log record\n".repeat(256);
    let mut offset = 0;
    for _ in 0..4096 {
        r.push(&line, &mut out).unwrap();
        assert!(r.retained_bytes() <= 12);
        for &byte in &out {
            assert_eq!(byte, expected[offset % expected.len()]);
            offset += 1;
        }
        out.clear();
    }
    r.finish(&mut out).unwrap();
    assert!(expected.ends_with(&out));
    assert_eq!(offset + out.len(), 4096 * expected.len());
}

#[test]
fn a_card_checksum_and_an_overlapping_literal_both_apply() {
    let p = Policy::compile_with_luhn(&["4111", r"\b[0-9]{16}\b"], &[], &[1]).unwrap();
    check(
        &p,
        b"A 4111111111111111 B 4111111111111112 C",
        b"A  B 111111111112 C",
    );
}

#[test]
fn packed_keys_and_variable_decimals_match_the_regex_oracle() {
    let strings: Vec<_> = (0..128)
        .map(|i| format!(r"\bREF{i:03}#[0-9]{{2,8}}\b"))
        .collect();
    let keys: Vec<_> = strings.iter().map(String::as_str).collect();
    let fast = Policy::compile(&keys, &[]).unwrap();
    let mut data = Vec::new();
    for i in 0..140 {
        for n in 0..11 {
            let left = if i % 5 == 4 { "_" } else { " " };
            let right = if i % 7 == 3 { "X" } else { "!" };
            let word = if n % 2 == 0 { "REF" } else { "ref" };
            let item = format!("{left}{word}{i:03}#{}{right}", "5".repeat(n));
            data.extend_from_slice(item.as_bytes());
        }
        data.extend_from_slice(b"\xff\x00\r\n");
    }
    data.extend_from_slice(b"ref127#22");
    let expected = oracle(&keys, &data);
    for chunk in [1, 2, 7, 12, 14, 15, 16, 31, 64, 4096, 65536] {
        assert_eq!(
            run(&fast, &data.chunks(chunk).collect::<Vec<_>>()),
            expected
        );
    }
}

#[test]
fn frequent_punctuation_and_different_initials_match_the_oracle() {
    for rules in [
        &[r"\bAA-[0-9]{2,5}\b", r"\bBB-[0-9]{2,5}\b"][..],
        &[r"\bAA-[0-9]{2,5}\b", r"\bAb-[0-9]{2,5}\b"],
        &[
            r"\bAA-[0-9]{2,5}[a-z]\b",
            r"\bBB:[0-9]{2,5}[a-z]\b",
            r"\bCc#[0-9]{2,5}[A-Z]\b",
            r"\bDd/[0-9]{2,5}[a-z]\b",
        ],
        &[r"\bAA-[0-9]{2,5}[af-z_]\b", r"\bBB:[0-9]{2,5}[af-z_]\b"],
        &[r"\bAA-[0-9]{2,5}[A-Z0-9]\b", r"\bBB:[0-9]{2,5}[A-Z0-9]\b"],
        &[r"\bAA-[0-9]{2,5}[a-f]\b", r"\bBB:[0-9]{2,5}[m-z]\b"],
        &["a#", "b!", "c-", "d:"],
        &["a#", "b!", "c-", "d:", "e/"],
    ] {
        let p = Policy::compile(rules, &[]).unwrap();
        // Shift each candidate through all lanes of the punctuation filter.
        let mut bytes = vec![];
        for _ in 0..40 {
            let start = bytes.len();
            bytes.extend_from_slice(
                b"----\xff-AA-09- aB-12345 bb-77! a#b!c-d:e/ AA-1: AA-111111 _BB-99 ",
            );
            bytes.extend_from_slice(
                b"aa-00A aa-11b aa-12\xff bb:77_ BB:09M bb:123456 Cc#99x dd/00y AA-12345Z\n",
            );
            while (bytes.len() - start) % 8 != 0 {
                bytes.push(b'-');
            }
            bytes.push(b' ');
        }
        let expected = oracle(rules, &bytes);
        for chunk in [1, 15, 32, 127, 128, 255, 1024, 4096] {
            assert_eq!(run(&p, &bytes.chunks(chunk).collect::<Vec<_>>()), expected);
        }
    }
}

#[test]
fn one_write_may_take_many_calls() {
    #[derive(Default)]
    struct OneAtATime(Vec<u8>);
    impl Write for OneAtATime {
        fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
            if let Some(&b) = bytes.first() {
                self.0.push(b);
                Ok(1)
            } else {
                Ok(0)
            }
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let p = Policy::compile(&["@TAG000!"], &[]).unwrap();
    let mut sink = OneAtATime::default();
    let mut r = p.redactor();
    r.push(b"clean bytes", &mut sink).unwrap();
    assert_eq!(sink.0, b"clean bytes");
    r.push(b" @tag", &mut sink).unwrap();
    r.push(b"000! end", &mut sink).unwrap();
    r.finish(&mut sink).unwrap();
    assert_eq!(sink.0, b"clean bytes  end");
}

#[test]
fn dense_alternatives_preserve_correlations_and_boundaries() {
    let rules: Vec<_> = (0..128)
        .map(|i| format!(r"\b(?:RQ|JB){i:03}[-_][0-9a-f]{{5}}\b"))
        .collect();
    let mut bytes = Vec::new();
    for i in 0..140 {
        bytes.extend_from_slice(format!("RQ{i:03}-a2fc0 jb{i:03}_1A2b3 JQ{i:03}-1a2b3 RB{i:03}_43210 RQ{i:03}_0000x xRQ{i:03}_abcdf JB{i:03}-abcde_ ").as_bytes());
        bytes.extend_from_slice(b"\xffJB000-ABCDE\x00");
    }
    for n in [1, 16, 64, 128] {
        let patterns: Vec<_> = rules[..n].iter().map(String::as_str).collect();
        let policy = Policy::compile(&patterns, &[]).unwrap();
        let expected = oracle(&patterns, &bytes);
        for chunk in [1, 8, 10, 11, 12, 29, 32, 256, 4096, 65536] {
            assert_eq!(
                run(&policy, &bytes.chunks(chunk).collect::<Vec<_>>()),
                expected
            );
        }
    }
}

#[test]
fn byte_classes_and_fallback_agree_with_whole_field_regexes() {
    let cases: &[(&[&str], &[u8])] = &[
        (
            &[r"(?:ab|cd)[:;][0-3]{2}", r"xy[:;][4-7]{2}"],
            b"ab:00 xy;43 xy:11 AD:12 cb:00 Cd;12",
        ),
        (
            &[r"(?-i:(ab|XY))#[\x00-\x02]"],
            b"ab#\x00AB#\x01XY#\x02XY#\x03",
        ),
        (
            &[r"(?:AB|XY){2}!", r"(?:ab|xy)(?:cd|mn)!"],
            b"AbXy! ABcd! xYmn! AXBy!",
        ),
        (&[r"[ad]#[ad]", r"[bc]#[bc]"], b"a#d#a#b#b#c#b#d#d"),
        (&[r"\b[a-z]/[0-9]\b"], b"q/1 q/12 z/1x X/1"),
        (&[r"[a-d]@[a-c]", r"[c-f]@[b-d]"], b"a@d c@d c@a f@a"),
        (&[r"\Ba#b", r"a#b\b"], b"xa#bx a#bx! a#b"),
        (&[r"\b[@a]b!/"], b"x@b!/ @b!/ ab!/"),
        (&[r"(?:AB|CD){10}!"], b"abababababababababab!"),
        (&[r"(?:AB|CD|EF){6}!"], b"abababababab! CDcdefefabAB!"),
        (&[r"[a-z]{1,3}#|[0-9]{2}#"], b"aaaa# 99#"),
    ];
    for &(rules, data) in cases {
        check(
            &Policy::compile(rules, &[]).unwrap(),
            data,
            &oracle(rules, data),
        );
    }
}

#[test]
fn late_valid_ids_survive_dense_near_misses_on_either_side_of_a_cut() {
    let rules = [r"\bID100-[0-9]{6}\b", r"\bID101-[0-9]{6}\b"];
    let p = Policy::compile(&rules, &[]).unwrap();
    for start in 0..64 {
        let mut bytes = vec![b' '; start];
        for _ in 0..4 {
            bytes.extend_from_slice(
                b"2026-01-02 api-worker node-07 ID100-54321X ID101-12345 ID101-1234567 ",
            );
        }
        bytes.extend_from_slice(b"id101-654321 / ID100-111111- xID100-222222 !ID101-000000");
        let expected = oracle(&rules, &bytes);
        for chunk in [1, 5, 6, 8, 11, 12, 13, 15, 31, 32, 64, 128, 256, 4096] {
            let mut r = p.redactor();
            let mut output = vec![];
            for part in bytes.chunks(chunk) {
                r.push(part, &mut output).unwrap();
                assert!(expected.starts_with(&output));
                assert!(r.retained_bytes() <= 13);
            }
            r.finish(&mut output).unwrap();
            assert_eq!(output, expected);
        }
    }
}

#[test]
fn an_isolated_marker_at_every_lane_still_reaches_the_verifier() {
    let policy = Policy::compile(&["@TAG000!"], &[]).unwrap();
    for offset in 0..=1040 {
        let mut bytes = vec![b'x'; 1048];
        bytes[offset..offset + 8].copy_from_slice(b"@tAG000!");
        for chunk in [512, 1024, 1048] {
            assert_eq!(
                run(&policy, &bytes.chunks(chunk).collect::<Vec<_>>()),
                vec![b'x'; 1040]
            );
        }
    }
}

#[test]
fn long_near_miss_runs_do_not_hide_matches_in_the_last_lane() {
    let rules = ["@tag000A", "@tag001B"];
    let p = Policy::compile(&rules, &[]).unwrap();
    let mut data = b"@tag000X @tag001x ".repeat(4000);
    for edge in [64, 128, 256, 4096, 8192, 65536] {
        data[edge - 3..edge + 5].copy_from_slice(b"@TAG001b");
    }
    let expected = oracle(&rules, &data);
    for n in [63, 64, 65, 128, 256, 4096, 65536, 72000] {
        assert_eq!(run(&p, &data.chunks(n).collect::<Vec<_>>()), expected);
    }
}

#[test]
fn short_reads_settle_original_bytes_across_changes_of_chunk_size() {
    for (rules, token, width) in [
        (vec!["@TAG001!", "@TAG002!"], "@tag002!", 8),
        (vec![r"\bID-[0-9]{2,8}\b"], "id-12345678", 11),
        (vec![r"\b(?:RQ|JB)[-_][0-9a-f]{5}\b"], "jb_a02ef", 8),
        (
            vec![
                r"\bA-[0-9]{2}\b",
                r"\bB#[0-9]{2}\b",
                r"\bC/[0-9]{2}\b",
                r"\bD:[0-9]{2}\b",
            ],
            "d:19",
            4,
        ),
        // '#' and '3' share a low nibble. A collision must never drop a start.
        (
            vec![r"\bA3[0-9]{2}\b", r"\bB#[0-9]{2}\b", r"\bC/[0-9]{2}\b"],
            "b#10",
            4,
        ),
        (vec!["!!!"], "!!!!!", 3),
        (vec![r"A{375,410}"], "A", 410),
    ] {
        let p = Policy::compile(&rules, &[]).unwrap();
        let mut bytes = vec![b' '; 8192];
        for (i, edge) in (128..8100).step_by(128).enumerate() {
            let at = edge - i % (token.len() + 1);
            bytes[at..at + token.len()].copy_from_slice(token.as_bytes());
            bytes[at - 1] = if i % 7 == 0 { b'x' } else { 0xff };
        }
        bytes[1300..1800].fill(b'A');
        bytes[4096..4480].fill(b'!');
        bytes.extend_from_slice(token.as_bytes());
        let expected = oracle(&rules, &bytes);
        for sizes in [
            &[256][..],
            &[64, 128, 192, 320, 384],
            &[1, 63, 255, 256, 257, 383, 384, 385, 411, 1024],
        ] {
            let mut r = p.redactor();
            let mut output = vec![];
            let mut at = 0;
            for &size in sizes.iter().cycle() {
                let end = (at + size).min(bytes.len());
                r.push(&bytes[at..end], &mut output).unwrap();
                assert!(expected.starts_with(&output));
                assert!(r.retained_bytes() <= width + 1);
                at = end;
                if end == bytes.len() {
                    break;
                }
            }
            r.finish(&mut output).unwrap();
            assert_eq!(output, expected, "{rules:?} {sizes:?}");
        }
    }
}

#[test]
fn decimal_verification_handles_every_byte_and_run_length() {
    let rules = [r"\bID-[0-9]{2,8}\b"];
    let p = Policy::compile(&rules, &[]).unwrap();
    let mut bytes = vec![];
    for n in 0..=9 {
        for b in 0..=255 {
            bytes.extend_from_slice(b" ID-");
            bytes.extend_from_slice(&b"012345678"[..n]);
            bytes.push(b);
            bytes.extend_from_slice(b"12 ");
        }
    }
    assert_eq!(
        run(&p, &bytes.chunks(256).collect::<Vec<_>>()),
        oracle(&rules, &bytes)
    );
}

#[test]
fn a_partial_write_in_a_short_batch_cannot_be_retried() {
    let p = Policy::compile(&["@abc!"], &[]).unwrap();
    let mut r = p.redactor();
    let mut input = [b' '; 256];
    input[32..37].copy_from_slice(b"@ABC!");
    let mut storage = [0; 35];
    let mut writer = &mut storage[..];
    let error = r.push(&input, &mut writer).unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::WriteZero);
    assert_eq!(storage, [b' '; 35]);
    assert!(r.push(&input, &mut vec![]).is_err());
    assert!(r.finish(&mut vec![]).is_err());
}

#[test]
fn clean_reads_and_punctuation_bursts_preserve_left_context() {
    for (rules, token) in [
        (vec![r"\b(?:RQ|JB)0[-_][0-9a-f]{5}\b"], "rq0-012ab"),
        (vec![r"\bK-[0-9]{2}[a-z_]\b"], "K-19_"),
        (vec![r"\bK-[0-9]{2,5}[a-z_]\b"], "K-12345a"),
        (vec![r"\bAB-CD\b"], "ab-cd"),
        (vec!["@abc!"], "@abc!"),
    ] {
        let p = Policy::compile(&rules, &[]).unwrap();
        let mut bytes = vec![];
        for size in [1, 8, 15, 16, 23, 31, 32, 33, 255, 256, 257, 384, 385, 1024] {
            for cut in 0..=token.len() {
                for left in [b'_', b' ', 0xff] {
                    bytes.clear();
                    bytes.resize(size * 3 + 2 * token.len(), b' ');
                    let at = size * 2 + token.len() - cut;
                    bytes[at - 1] = left;
                    bytes[at..at + token.len()].copy_from_slice(token.as_bytes());
                    let first = size * 2 + token.len();
                    let parts = [
                        &bytes[..token.len()],
                        &bytes[token.len()..token.len() + size],
                        &bytes[token.len() + size..first],
                        &bytes[first..],
                    ];
                    assert_eq!(
                        run(&p, &parts),
                        oracle(&rules, &bytes),
                        "{rules:?} {size} {cut}"
                    );
                }
            }
        }
        for count in [3, 8, 9, 16, 17, 65] {
            bytes = vec![b' '; 768];
            bytes[260..260 + count].fill(b'-');
            bytes[512 - 2..512 - 2 + token.len()].copy_from_slice(token.as_bytes());
            bytes.extend_from_slice(token.as_bytes());
            assert_eq!(
                run(&p, &bytes.chunks(256).collect::<Vec<_>>()),
                oracle(&rules, &bytes)
            );
        }
    }
}

#[test]
fn packed_key_collisions_and_noisy_literal_probes_preserve_the_union() {
    for count in [16, 64, 128] {
        for literal in [true, false] {
            let keys: Vec<_> = (0..count)
                .map(|i| {
                    if literal {
                        format!("@TAG{i:03}!")
                    } else {
                        format!(r"\bID{i:03}-[0-9]{{2,8}}\b")
                    }
                })
                .collect();
            let rules: Vec<_> = keys.iter().map(String::as_str).collect();
            let p = Policy::compile(&rules, &[]).unwrap();
            let mut bytes = b"team@example.test routing to a@b".repeat(14);
            for i in 0..=count {
                bytes.extend_from_slice(
                    format!(" @tag{i:03}! id{i:03}-12 ID{i:03}-12345678 ").as_bytes(),
                );
            }
            let expected = oracle(&rules, &bytes);
            for size in [32, 256, 384, 385, 4096, 65536] {
                assert_eq!(run(&p, &bytes.chunks(size).collect::<Vec<_>>()), expected);
            }
        }
    }
}

#[test]
fn short_log_reads_keep_late_and_overlapping_candidates() {
    for (rules, marker) in [
        (vec![r"\bID-[0-9]{2,8}\b"], "id-1234"),
        (vec![r"\b(?:AB|XY)0[-_][a-f0-9]{3}\b"], "xy0_abc"),
        (
            vec![
                r"\bA-[0-9]{2}\b",
                r"\bB:[0-9]{2}\b",
                r"\bC/[0-9]{2}\b",
                r"\bD#[0-9]{2}\b",
            ],
            "C/21",
        ),
        (vec!["@AA@", "@BB@"], "@AA@BB@"),
        (vec!["!!!"], "!!!!!!!!!!!!!!!!!"),
        (
            vec![r"\bX-[0-9]{34}\b"],
            "x-1234567890123456789012345678901234",
        ),
    ] {
        let policy = Policy::compile(&rules, &[]).unwrap();
        for len in 16..=32 {
            let mut data = vec![b' '; len * 72];
            // Exercise every lane, including starts needing a later byte
            // to decide the final word boundary.
            for lane in 0..len {
                let at = lane * len * 2 + len + lane;
                data[at - 1] = if lane % 7 == 0 { b'_' } else { 0xff };
                data[at..at + marker.len()].copy_from_slice(marker.as_bytes());
            }
            data.extend_from_slice(b"---/: # - @@@@  ");
            data.extend_from_slice(marker.as_bytes());
            let expected = oracle(&rules, &data);
            let mut out = vec![];
            let mut stream = policy.redactor();
            for part in data.chunks(len) {
                stream.push(part, &mut out).unwrap();
                assert!(expected.starts_with(&out));
                assert!(stream.retained_bytes() <= 37);
            }
            stream.finish(&mut out).unwrap();
            assert_eq!(out, expected, "{rules:?}, {len}");
        }
    }
}

#[test]
fn changing_probe_lengths_preserves_pending_prefixes_and_boundaries() {
    let rules = [r"\b(?:RQ|JB)007[-_][0-9a-f]{5}\b"];
    let p = Policy::compile(&rules, &[]).unwrap();
    let mut data = vec![b' '; 32768];
    let sizes = [1024, 24, 384, 385, 1, 8, 16, 32, 256, 4096];
    let mut at = 0;
    let mut cuts = vec![];
    for (i, &size) in sizes.iter().cycle().enumerate() {
        at += size;
        if at + 12 >= data.len() {
            break;
        }
        let start = at - i % 12;
        data[start..start + 11].copy_from_slice(b"JB007-a1234");
        cuts.push(at);
    }
    let mut prev = 0;
    cuts.push(data.len());
    let parts: Vec<_> = cuts
        .into_iter()
        .map(|end| {
            let part = &data[prev..end];
            prev = end;
            part
        })
        .collect();
    assert_eq!(run(&p, &parts), oracle(&rules, &data));
}

#[test]
fn clean_reads_shift_left_context_one_byte_at_a_time() {
    for offset in 1..=10 {
        let prefix = "A".repeat(offset);
        let rule = format!(r"\b{prefix}-[0-9]{{2}}\b");
        let rules = [rule.as_str()];
        let p = Policy::compile(&rules, &[]).unwrap();
        let input = format!("abcd0123456789 {prefix}-12 _{prefix}-12 {prefix}-3X {prefix}-34");
        let bytes = input.as_bytes();
        let expected = oracle(&rules, bytes);
        assert_eq!(run(&p, &bytes.chunks(1).collect::<Vec<_>>()), expected);
    }
}

#[test]
fn wide_clean_reads_detect_each_separator_at_block_edges() {
    // '-' and '=' share the same low nibble in the second policy.
    for last in ['#', '='] {
        let fourth = format!(r"\bD{last}[0-9]{{2}}\b");
        let rules = [
            r"\bA-[0-9]{2}\b",
            r"\bB:[0-9]{2}\b",
            r"\bC/[0-9]{2}\b",
            &fourth,
        ];
        let p = Policy::compile(&rules, &[]).unwrap();
        for size in [385, 511, 512, 513, 1024, 4096] {
            let mut data = vec![0xff; size * 3];
            for (first, sep) in [(b'a', b'-'), (b'B', b':'), (b'c', b'/'), (b'D', last as u8)] {
                for pos in [0, 1, 15, 16, 127, 255, 256, 257, size - 2, size - 1] {
                    let at = data.len() + pos - 1;
                    data.resize(data.len() + size * 3, 0xff);
                    data[at..at + 4].copy_from_slice(&[first, sep, b'1', b'2']);
                }
            }
            let expected = oracle(&rules, &data);
            assert_eq!(expected.len(), data.len() - 4 * 4 * 10);
            assert_eq!(run(&p, &data.chunks(size).collect::<Vec<_>>()), expected);
        }
    }
}

#[test]
fn near_miss_batches_keep_valid_ids_including_incomplete_digits() {
    let rules = [r"\bID007-[0-9]{6}\b"];
    let policy = Policy::compile(&rules, &[]).unwrap();
    for size in [128, 192, 255, 256, 257, 320, 384, 385] {
        for tail in 0..=12 {
            // Four invalid final digits, followed by a valid ID straddling
            // a read boundary. One more valid ID touches the field end.
            let mut bytes = vec![b' '; size * 4];
            for at in [size - 5, size + 22, size + 46, size + 73] {
                bytes[at..at + 12].copy_from_slice(b"ID007-12345x");
            }
            let at = 2 * size - tail;
            bytes[at..at + 12].copy_from_slice(b"id007-123456");
            bytes.extend_from_slice(b"ID007-100000");
            let expected = oracle(&rules, &bytes);
            assert_eq!(expected.len(), bytes.len() - 24);
            assert_eq!(
                run(&policy, &bytes.chunks(size).collect::<Vec<_>>()),
                expected
            );
        }
    }
}

#[test]
fn clean_write_failure_after_pending_bytes_is_terminal() {
    let p = Policy::compile(&[r"\bID007-[0-9]{6}\b"], &[]).unwrap();
    let mut r = p.redactor();
    let mut storage = [0u8; 256];
    let mut sink = &mut storage[..];
    r.push(&[b'a'; 256], &mut sink).unwrap();
    assert!(r.push(&[b'b'; 256], &mut sink).is_err());
    assert!(r.push(b"more", &mut sink).is_err());
    assert!(r.finish(&mut sink).is_err());
    assert_eq!(storage, [b'a'; 256]);
}

#[test]
fn punctuation_bursts_keep_valid_suffixes_across_the_candidate_limit() {
    let rules = [
        r"\bA-[0-9]{2}[a-z_]\b",
        r"\bB:[0-9]{2}[a-z_]\b",
        r"\bC/[0-9]{2}[a-z_]\b",
        r"\bD#[0-9]{2}[a-z_]\b",
    ];
    let policy = Policy::compile(&rules, &[]).unwrap();
    for size in [256, 320, 384] {
        for count in [16, 17, 31, 32, 33] {
            for cut in 2..=6 {
                let mut bytes = vec![b' '; size];
                for i in 1..count {
                    bytes.extend_from_slice(if i % 2 == 0 { b"A-122 " } else { b"B:345 " });
                }
                bytes.resize(2 * size - cut, b' ');
                bytes.extend_from_slice(b"d#12_ C/34Z ");
                bytes.resize(3 * size, b' ');
                let expected = oracle(&rules, &bytes);
                assert_eq!(expected.len(), bytes.len() - 10);
                assert_eq!(
                    run(&policy, &bytes.chunks(size).collect::<Vec<_>>()),
                    expected
                );
            }
        }
    }
}

#[test]
fn mixed_prefix_tables_preserve_all_128_routes_and_near_misses() {
    let layouts = [("IT", '-'), ("OR", '#'), ("TK", ':'), ("CX", '/')];
    let mut patterns = vec![];
    let mut data = vec![];
    for i in 0..128 {
        let (head, sep) = layouts[i % 4];
        let (_, wrong) = layouts[(i + 1) % 4];
        patterns.push(format!(r"\b{head}{i:03}{sep}[0-9]{{5}}[a-z]\b"));
        let line =
            format!(" {head}{i:03}{sep}12345Z {head}{i:03}{wrong}12345Z {head}{i:03}{sep}123456 ");
        data.extend_from_slice(line.to_ascii_lowercase().as_bytes());
    }
    let rules: Vec<_> = patterns.iter().map(String::as_str).collect();
    let policy = Policy::compile(&rules, &[]).unwrap();
    let expected = oracle(&rules, &data);
    assert_eq!(expected.len(), data.len() - 128 * 12);
    for size in [1, 31, 32, 33, 256, 385, 4096, 65536] {
        assert_eq!(
            run(&policy, &data.chunks(size).collect::<Vec<_>>()),
            expected
        );
    }
}

#[test]
fn thirty_two_byte_reads_settle_every_lane_and_restore_the_tail() {
    for (patterns, token) in [
        (vec![r"\bA-[0-9]{3}\b"], "a-012"),
        (vec![r"\bID123-[0-9]{2,8}\b"], "ID123-01234567"),
        (vec![r"\b(?:AB|XY)012[-_][a-f0-9]{5}\b"], "xY012_f0e1a"),
        (
            vec![
                r"\bA-[0-9]{2}\b",
                r"\bB:[0-9]{2}\b",
                r"\bC/[0-9]{2}\b",
                r"\bD#[0-9]{2}\b",
            ],
            "d#99",
        ),
        (
            vec![r"\bA-[0-9]{2}\b", r"\bB=[0-9]{2}\b", r"\bC/[0-9]{2}\b"],
            "b=13",
        ),
        (vec![r"XX@XX"], "xx@xx@xx"),
        (vec!["ABCDE12#"], "abcde12#"),
        (
            vec![r"aa-[a-z]{40}"],
            "aa-abcdefghijklmnopqrstuvwxyzabcdefghijklmn",
        ),
    ] {
        let policy = Policy::compile(&patterns, &[]).unwrap();
        for lane in 0..32 {
            let mut data = vec![b' '; 384];
            let at = 64 + lane;
            data[at - 1] = 0xff;
            data[at..at + token.len()].copy_from_slice(token.as_bytes());
            data[155..165].copy_from_slice(b"#/:---/-:#");
            data[187..187 + token.len()].copy_from_slice(token.as_bytes());
            data[285..285 + token.len()].copy_from_slice(token.as_bytes());
            data.extend_from_slice(&token.as_bytes()[..token.len() - 1]);
            let expected = oracle(&patterns, &data);
            for step in [0, 1, 8, 31, 32, 33, 64, 129] {
                let mut r = policy.redactor();
                let mut out = vec![];
                let mut rest = data.as_slice();
                for len in [32, 32, 32, step, 32, 32, 32, 32, 32, 32] {
                    let (part, after) = rest.split_at(len.min(rest.len()));
                    rest = after;
                    r.push(part, &mut out).unwrap();
                    assert!(expected.starts_with(&out), "{patterns:?} {lane} {step}");
                    assert!(r.retained_bytes() <= token.len() + 1);
                }
                for part in rest.chunks(32) {
                    r.push(part, &mut out).unwrap();
                }
                r.finish(&mut out).unwrap();
                assert_eq!(out, expected, "{patterns:?} {lane} {step}");
            }
        }
    }
}

#[test]
fn deferred_literals_keep_original_bytes_on_match_miss_and_eof() {
    for width in 1..=8 {
        let key = format!("@{}", "q".repeat(width - 1));
        let rules = [key.as_str()];
        let policy = Policy::compile(&rules, &[]).unwrap();
        for offset in 0..32 {
            for last in [b'Q', 0xff, b'@'] {
                let mut field: Vec<_> = (0..128u8).map(|i| i.wrapping_add(101)).collect();
                let at = 32 + offset;
                field[at..at + width].copy_from_slice(key.as_bytes());
                if width > 1 {
                    field[at + width - 1] = last;
                }
                let expected = oracle(&rules, &field);
                for next in [1, 31, 32, 33, 64] {
                    let mut r = policy.redactor();
                    let mut out = vec![];
                    for part in [
                        &field[..32],
                        &field[32..64],
                        &field[64..64 + next],
                        &field[64 + next..],
                    ] {
                        r.push(part, &mut out).unwrap();
                        assert!(r.retained_bytes() <= width + 1);
                        assert!(expected.starts_with(&out));
                    }
                    r.finish(&mut out).unwrap();
                    assert_eq!(out, expected);
                }
                assert_eq!(
                    run(&policy, &[&field[..32], &field[32..64]]),
                    oracle(&rules, &field[..64])
                );
            }
        }
    }
}

#[test]
fn short_window_releases_clean_bytes_and_fails_closed_on_write_error() {
    let policy = Policy::compile(&[r"\bID123-[0-9]{6}\b"], &[]).unwrap();
    let mut storage = [0u8; 65];
    let mut sink = &mut storage[..];
    let mut stream = policy.redactor();
    stream.push(&[b'x'; 32], &mut sink).unwrap();
    assert_eq!(sink.len(), 38);
    stream.push(&[b'y'; 32], &mut sink).unwrap();
    assert_eq!(sink.len(), 6);
    assert_eq!(stream.retained_bytes(), 6);
    assert!(stream.push(&[b'z'; 32], &mut sink).is_err());
    assert!(stream.push(&[b'q'; 32], &mut sink).is_err());
    assert!(stream.finish(&mut sink).is_err());
    assert_eq!(&storage[..32], &[b'x'; 32]);
    assert_eq!(&storage[32..64], &[b'y'; 32]);
    assert_eq!(storage[64], b'z');
}

#[test]
fn column_windows_validate_every_position_and_alternative() {
    for width in 4..=16 {
        let pattern = format!(r"(?:AB|CD)[-_][0-9a-f]{{{}}}", width - 3);
        let rules = [pattern.as_str()];
        let policy = Policy::compile(&rules, &[]).unwrap();
        let token = format!("CD_{}", "f".repeat(width - 3));
        let mut data = vec![b' '; 29];
        for pos in 0..width {
            let mut bad = token.as_bytes().to_vec();
            bad[pos] = b'!';
            data.extend_from_slice(&bad);
            data.extend_from_slice(b" AD_");
            data.extend_from_slice(&token.as_bytes()[3..]);
            data.push(b' ');
            data.extend_from_slice(token.as_bytes());
            data.resize(data.len() + 33, b' ');
        }
        let expected = oracle(&rules, &data);
        assert_eq!(expected.len(), data.len() - width * width);
        for size in [8, 32, 64, 256, 1024] {
            assert_eq!(
                run(&policy, &data.chunks(size).collect::<Vec<_>>()),
                expected,
                "{width} at {size}"
            );
        }
    }
}

#[test]
fn separate_deletion_streams_outlive_the_policy_handle() {
    let policy = std::sync::Arc::new(Policy::compile(&["abc", "bcd"], &[]).unwrap());
    let (mut first, mut second) = (policy.redactor_shared(), policy.redactor_shared());
    drop(policy);
    let (mut a, mut b) = (vec![], vec![]);
    first.push(b"1ab", &mut a).unwrap();
    second.push(b"2ab", &mut b).unwrap();
    first.push(b"cd!", &mut a).unwrap();
    second.finish(&mut b).unwrap();
    first.finish(&mut a).unwrap();
    assert_eq!(a, b"1!");
    assert_eq!(b, b"2ab");
}

#[test]
fn replacement_groups_cross_reads_and_do_not_rescan_markers() {
    let p = std::sync::Arc::new(Policy::compile(&["ab", "bc", "cde", "xy"], &[]).unwrap());
    for size in 1..=20 {
        let mut r = p.replacer_shared(b"ab");
        let mut out = Vec::new();
        for chunk in b"\xffabcdexy!abcde".chunks(size) {
            r.push(chunk, &mut out).unwrap();
            assert!(r.retained_bytes() <= 4);
            assert!(b"\xffabab!ab".starts_with(&out));
        }
        assert_eq!(r.finish(&mut out).unwrap(), 3);
        assert_eq!(out, b"\xffabab!ab");
    }
    let mut r = p.replacer_shared(b"X");
    let mut sink = &mut [0u8; 0][..];
    assert!(r.push(b"abcdexy", &mut sink).is_err());
    assert!(r.push(b"again", &mut Vec::new()).is_err());
    assert!(r.finish(&mut Vec::new()).is_err());
}

#[test]
fn shared_streams_and_replacement_across_internal_boundary() {
    fn thread_safe<T: Send + Sync>() {}
    thread_safe::<Policy>();
    let p = std::sync::Arc::new(Policy::compile(&["abc", "bcd"], &[]).unwrap());
    fn check<T: Send + Sync>(_: &T) {}
    check(&p.redactor_shared());
    let mut r = p.replacer_shared(b"*");
    check(&r);
    let mut input = vec![b'-'; 16382];
    input.extend_from_slice(b"abcdabc");
    let mut out = Vec::new();
    r.push(&input, &mut out).unwrap();
    assert_eq!(r.finish(&mut out).unwrap(), 2);
    assert_eq!(&out[16382..], b"**");
}

#[test]
fn backpressure_retries_only_pending_output() {
    use std::io::ErrorKind;
    let rules = streamredact::presets::expand(&["pii-kr"], &["abc", "bcd"]).unwrap();
    let policy = std::sync::Arc::new(Policy::from_rules(&rules).unwrap());
    let mut field = policy.replacer_shared(b"");
    let mut pending = Vec::new();
    struct Slow(Vec<u8>, bool);
    impl Write for Slow {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            self.1 = !self.1;
            if self.1 {
                return Err(ErrorKind::WouldBlock.into());
            }
            let n = buf.len().min(2);
            self.0.extend_from_slice(&buf[..n]);
            Ok(n)
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    fn drain(sink: &mut Slow, pending: &mut Vec<u8>) {
        let mut offset = 0;
        while offset < pending.len() {
            match sink.write(&pending[offset..]) {
                Err(e) if e.kind() == ErrorKind::WouldBlock => continue, // simulate next readiness
                Ok(n) if n > 0 => offset += n,
                other => panic!("{other:?}"),
            }
        }
        pending.clear();
    }
    let mut delivered = Slow(Vec::new(), false);
    for input in [&[b'x'; 128][..], b"start ab", b"cd end"] {
        field.push(input, &mut pending).unwrap();
        drain(&mut delivered, &mut pending);
    }
    assert_eq!(field.finish(&mut pending).unwrap(), 1);
    drain(&mut delivered, &mut pending);
    assert_eq!(delivered.0, [&[b'x'; 128][..], b"start  end"].concat());
    let mut field = policy.replacer_shared(b"*");
    let mut sink = Blocked;
    struct Blocked;
    impl Write for Blocked {
        fn write(&mut self, _: &[u8]) -> io::Result<usize> {
            Err(ErrorKind::WouldBlock.into())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    assert_eq!(
        field.push(&[b'x'; 2048], &mut sink).unwrap_err().kind(),
        ErrorKind::WouldBlock
    );
    assert!(field.finish(&mut Vec::new()).is_err());
}

#[test]
fn resume_a_thousand_fields_without_replaying_input() {
    struct Sink(u64, Vec<u8>);
    impl Write for Sink {
        fn write(&mut self, data: &[u8]) -> io::Result<usize> {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1);
            match self.0 % 5 {
                0 => Err(io::ErrorKind::WouldBlock.into()),
                1 => Err(io::ErrorKind::Interrupted.into()),
                _ => {
                    let n = (1 + (self.0 % 4) as usize).min(data.len());
                    self.1.extend_from_slice(&data[..n]);
                    Ok(n)
                }
            }
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let policy = Policy::compile(&["DEMO-[0-9]{6}"], &[]).unwrap();
    for seed in 0..1000 {
        let mut field = policy.redactor();
        let mut pending = streamredact::PendingOutput::default();
        let mut sink = Sink(seed, Vec::new());
        let mut drain = |p: &mut streamredact::PendingOutput| {
            while let Err(e) = p.drain_to(&mut sink) {
                assert_eq!(e.kind(), io::ErrorKind::WouldBlock);
                assert!(p.remaining() > 0);
                assert_eq!(
                    p.stage::<()>(|_| panic!("busy")).unwrap_err().kind(),
                    io::ErrorKind::WouldBlock
                );
            }
        };
        for chunk in b"start DEMO-123456 end suffix".chunks(1 + seed as usize % 16) {
            pending.stage(|buf| field.push(chunk, buf)).unwrap();
            drain(&mut pending);
        }
        pending.stage(|buf| field.finish(buf)).unwrap();
        drain(&mut pending);
        assert_eq!(sink.1, b"start  end suffix");
        assert_eq!(pending.remaining(), 0);
    }
}

#[test]
fn staging_failures_are_terminal_and_large_spikes_are_released() {
    use streamredact::PendingOutput;
    let mut out = PendingOutput::default();
    for _ in 0..1000 {
        out.stage(|bytes| {
            bytes.resize(PendingOutput::REUSE_LIMIT + 1, 1);
            Ok(())
        })
        .unwrap();
        assert!(out.capacity() > PendingOutput::REUSE_LIMIT);
        out.drain_to(&mut io::sink()).unwrap();
        assert!(out.capacity() <= PendingOutput::REUSE_LIMIT);
    }
    let err = out
        .stage::<()>(|buf| {
            buf.extend_from_slice(b"partial");
            Err(io::ErrorKind::InvalidData.into())
        })
        .unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::InvalidData);
    assert_eq!(out.remaining(), 0);
    assert!(out.stage::<()>(|_| panic!("must not replay")).is_err());
    assert!(out.drain_to(&mut io::sink()).is_err());
}

#[test]
fn optimized_markers_match_reference_across_batches_and_pushes() {
    for (patterns, sample) in [
        (vec!["ab-", "b-a"], "ab-ab-ab-!AB-AB-"),
        (
            vec![r"\bID00-[0-9]{4,8}\b", r"\bID01-[0-9]{4,8}\b"],
            " ID00-123 id01-1234 ID00-12345678 ID00-123456789 XID01-1234 ",
        ),
        (
            vec![r"\bID-[0-9]{2,5}[A-C]\b"],
            " id-09a ID-12345C ID-123456C ID-01D ",
        ),
        (vec!["DEMO-[0-9]{6}"], "demo-123456DEMO-654321.DEMO-12345x"),
        (vec!["a[ab]a", "b[ab]b"], "aaaaabbb#aaabbb!"),
        (vec![r"\bZ[0-9]{3}Q\b"], " Z123Q Z000Qx.YZ123Q "),
    ] {
        let fast = std::sync::Arc::new(Policy::compile(&patterns, &[]).unwrap());
        let reference = std::sync::Arc::new(Policy::compile_reference(&patterns, &[]).unwrap());
        let input = sample.repeat(1100);
        for marker in [b"[REDACTED]".as_slice(), b""] {
            let run = |policy: &std::sync::Arc<Policy>, size| {
                let mut r = policy.replacer_shared(marker);
                let mut out = Vec::new();
                for chunk in input.as_bytes().chunks(size) {
                    r.push(chunk, &mut out).unwrap();
                }
                (r.finish(&mut out).unwrap(), out)
            };
            let expected = run(&reference, input.len());
            for policy in [&fast, &reference] {
                let mut out = Vec::new();
                let count = policy
                    .replace_field(input.as_bytes(), marker, &mut out)
                    .unwrap();
                assert_eq!((count, out), expected, "{patterns:?} borrowed");
            }
            for size in [1, 3, 17, 256, 16383, 16384, input.len()] {
                assert_eq!(run(&fast, size), expected, "{patterns:?} {size}");
            }
        }
    }
    let policy = std::sync::Arc::new(Policy::compile(&["DEMO-[0-9]{6}"], &[]).unwrap());
    let mut stream = policy.replacer_shared(b"*");
    assert!(stream.push(b"DEMO-123456!", &mut &mut [][..]).is_err());
    assert!(stream.finish(&mut Vec::new()).is_err());
}

#[test]
fn complete_marker_field_preserves_context_and_propagates_errors() {
    for patterns in [
        vec![r"\babc\b", r"abc[A-Z]{1,7}", "bcdef"],
        vec!["abab", "baba", "abc", "abcdef"],
        vec![r"abc.{1,3}ab", "def", r"AB[ab]{1,6}"],
        vec![r"\bDEMO-[0-9]{6}\b"],
    ] {
        let p = std::sync::Arc::new(Policy::compile(&patterns, &[]).unwrap());
        let mut empty = Vec::new();
        assert_eq!(p.replace_field(b"", b"*", &mut empty).unwrap(), 0);
        assert!(empty.is_empty());
        for offset in [0, 1, 16378, 16383, 16384, 32767, 1048575] {
            let mut data = vec![b'x'; offset];
            data.extend_from_slice(b"abc abc abcdef abaBABa DEMO-123456 \xffdef");
            let mut expected = Vec::new();
            let mut stream = p.replacer_shared(b"<id>");
            for chunk in data.chunks(1001) {
                stream.push(chunk, &mut expected).unwrap();
            }
            let groups = stream.finish(&mut expected).unwrap();
            let mut out = Vec::new();
            let actual = p.replace_field(&data, b"<id>", &mut out).unwrap();
            assert_eq!(actual, groups);
            assert!(out == expected, "{patterns:?} at {offset}");
            assert!(p.replace_field(&data, b"<id>", &mut &mut [][..]).is_err());
        }
    }
}
