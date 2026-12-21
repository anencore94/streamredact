//! A tool log contains plausible order IDs and a real checksum-valid test number.
use std::sync::Arc;
use streamredact::{Hit, Policy};

const CARD: &str = r"\b4[0-9]{3}(?:[ -]?[0-9]{4}){3}\b";

fn scan(p: &Policy, bytes: &[u8], width: usize) -> Option<Hit> {
    let mut s = p.scan();
    for piece in bytes.chunks(width) {
        s.push(piece);
    }
    s.finish()
}

#[test]
fn checksum_keeps_later_overlapping_and_tied_matches() {
    let policy = Arc::new(Policy::compile_with_luhn(&[CARD], &[], &[0]).unwrap());
    let bad = b"4111111111111119";
    assert!(scan(&Policy::compile(&[CARD], &[]).unwrap(), bad, 1).is_some());
    assert!(scan(&policy, bad, 1).is_none());
    for text in [
        "4111111111111111",
        "4242-4242-4242-4242",
        "4111 1111 1111 1111",
    ] {
        for cut in 0..=text.len() {
            let mut turns = policy.turn_scan();
            if cut < text.len() {
                assert!(!turns.inspect(&text.as_bytes()[..cut]));
                assert!(turns.inspect(&text.as_bytes()[cut..]));
            }
        }
        let mut data = vec![b' '; 16360];
        data.extend_from_slice(bad);
        data.push(b' ');
        let start = data.len();
        data.extend_from_slice(text.as_bytes());
        let mut masked = Vec::new();
        assert_eq!(
            policy.replace_field(&data, b"[ID]", &mut masked).unwrap(),
            1
        );
        assert_eq!(&masked[..start], &data[..start]);
        assert_eq!(&masked[start..], b"[ID]");
        for chunk in [1, 13, 16384, data.len()] {
            assert_eq!(
                scan(&policy, &data, chunk),
                Some(Hit {
                    rule: 0,
                    start,
                    end: data.len()
                })
            );
        }
    }
    for (extra, start) in [(r"4111", 0), (r"1119", 12)] {
        let other = Policy::compile_with_luhn(&[CARD, extra], &[], &[0]).unwrap();
        assert_eq!(
            scan(&other, bad, 1),
            Some(Hit {
                rule: 1,
                start,
                end: start + 4
            })
        );
    }
    for indices in [&[1][..], &[0, 0], &[usize::MAX]] {
        assert!(Policy::compile_with_luhn(&[CARD], &[], indices).is_err());
    }
    let odd = Policy::compile_with_luhn(&[r"[0-9]{15}"], &[], &[0]).unwrap();
    assert!(scan(&odd, b"378282246310005", 1).is_some());
    assert!(scan(&odd, b"378282246310006", 1).is_none());
}

#[test]
fn identifier_layouts_follow_the_per_rule_oracle() {
    for delimiter in ["-", "_", ":", "/", "#"] {
        for n in [1, 6, 64] {
            let a = format!(r"\bA_1{delimiter}[0-9]{{{n}}}\b");
            let b = format!(r"\bAz2{delimiter}[0-9]{{{n}}}\b");
            let dup = b.to_ascii_lowercase();
            let rules = [a.as_str(), b.as_str(), dup.as_str()];
            let fast = Policy::compile(&rules, &[]).unwrap();
            let oracle = Policy::compile_reference(&rules, &[]).unwrap();
            let value = format!("aZ2{delimiter}{}", "7".repeat(n));
            for case in [
                value.clone(),
                format!("x{value}"),
                format!("{value}_"),
                format!("{value}1"),
                format!(" {value}!"),
                format!(" {value}x A_1{delimiter}{}", "0".repeat(n)),
                format!(" {value}x {}.", value.replace('7', "z")),
            ] {
                let mut data = vec![b' '; 16382];
                data.extend_from_slice(case.as_bytes());
                let expected = scan(&oracle, &data, data.len());
                for chunk in [1, 127, data.len()] {
                    assert_eq!(scan(&fast, &data, chunk), expected, "{case}");
                }
            }
        }
    }
    let mixed = [r"\bFOO-[0-9]{3}\b", r"\bB.R-[0-9]{3}\b"];
    assert_eq!(
        scan(&Policy::compile(&mixed, &[]).unwrap(), b"bar-123", 1)
            .unwrap()
            .rule,
        1
    );
}

#[test]
fn dense_identifier_candidates_preserve_boundaries_and_the_first_hit() {
    for sep in ["-", "_", ":", "/", "#"] {
        for digits in [1, 6, 64] {
            let a = format!(r"\bLab{sep}[0-9]{{{digits}}}\b");
            let b = format!(r"\bDev{sep}[0-9]{{{digits}}}\b");
            let names = [a.as_str(), b.as_str()];
            for rules in [&names[..1], &names[..]] {
                let fast = Policy::compile(rules, &[]).unwrap();
                let reference = Policy::compile_reference(rules, &[]).unwrap();
                let prefix = format!(" lAb{sep}{}", "0".repeat(digits - 1));
                let miss = format!("{prefix}x{prefix}:{prefix}4_");
                for length in [512, 16380, 16384, 32768, 65535] {
                    let mut data = miss.repeat(length / miss.len() + 1).into_bytes();
                    data.truncate(length);
                    data.extend_from_slice(
                        format!(" dev{sep}{}!{prefix}9", "8".repeat(digits)).as_bytes(),
                    );
                    let expected = reference.first_match(&data);
                    assert!(expected.is_some());
                    assert_eq!(fast.first_match(&data), expected);
                    for chunk in [255, 16384, 32769, data.len()] {
                        assert_eq!(scan(&fast, &data, chunk), expected);
                    }
                }
            }
        }
    }
}

#[test]
fn single_identifier_keeps_the_first_duplicate_and_rejects_wrong_prefixes() {
    let rules = [r"\bLab-[0-9]{3}\b", r"\blAB-[0-9]{3}\b"];
    for n in [1, 2] {
        let p = Policy::compile(&rules[..n], &[]).unwrap();
        let reference = Policy::compile_reference(&rules[..n], &[]).unwrap();
        let mut data = b" Tag-123 lab-19x LAB-19: LAB-19? ".repeat(128);
        assert_eq!(p.first_match(&data), None);
        let start = data.len();
        data.extend_from_slice(b"LaB-002");
        let expected = Some(Hit {
            rule: 0,
            start,
            end: data.len(),
        });
        assert_eq!(reference.first_match(&data), expected);
        for size in [1, 256, 4096, data.len()] {
            assert_eq!(scan(&p, &data, size), expected);
        }
    }
}

#[test]
fn optional_identifier_boundaries_match_regex_for_every_neighbor_byte() {
    for left in ["", r"\b"] {
        for right in ["", r"\b"] {
            let a = format!(r"{left}Lab-[0-9]{{3}}{right}");
            let b = format!(r"{left}Dev-[0-9]{{3}}{right}");
            let rules = [a.as_str(), b.as_str()];
            for n in [1, 2] {
                let fast = Policy::compile(&rules[..n], &[]).unwrap();
                let reference = Policy::compile_reference(&rules[..n], &[]).unwrap();
                for neighbor in 0..=u8::MAX {
                    for (before, after) in [(neighbor, b'.'), (b'.', neighbor)] {
                        let mut text = *b".lAB-123. DeV-456 Lab-789";
                        text[0] = before;
                        text[8] = after;
                        let expected = reference.first_match(&text);
                        assert_eq!(fast.first_match(&text), expected);
                        assert_eq!(scan(&fast, &text, 4), expected);
                    }
                }
                let mut data = vec![b'x'; 16380];
                data.extend_from_slice(b"lab-1234dev-2345 LAB-789!");
                assert_eq!(scan(&fast, &data, 16384), reference.first_match(&data));
            }
        }
    }
}

#[test]
fn mixed_boundaries_preserve_the_eligible_rule_at_a_tie() {
    let rules = [r"\bLab-[0-9]{3}\b", r"Lab-[0-9]{3}\b", r"Lab-[0-9]{3}"];
    let policy = Policy::compile(&rules, &[]).unwrap();
    for (text, rule) in [(" Lab-123!", 0), ("xLab-123!", 1), ("xLab-1234", 2)] {
        let hit = policy.first_match(text.as_bytes()).unwrap();
        assert_eq!(
            hit,
            Hit {
                rule,
                start: 1,
                end: 8
            }
        );
    }
}

#[test]
fn full_identifier_table_keeps_priority_and_validates_the_last_rule() {
    let patterns: Vec<_> = (0..128)
        .map(|i| format!(r"\bLab{i:03}-[0-9]{{6}}\b"))
        .collect();
    let mut rules: Vec<_> = patterns.iter().map(String::as_str).collect();
    let data = b"xlab127-123456 LAB127-654321 lab000-000000";
    for last in [rules[127], r"\bLAB000-[0-9]{6}\b", r"\blab127-\d{6}\b"] {
        rules[127] = last;
        let fast = Policy::compile(&rules, &[]).unwrap();
        let reference = Policy::compile_reference(&rules, &[]).unwrap();
        let expected = reference.first_match(data);
        assert!(expected.is_some());
        for chunk in 1..=data.len() {
            assert_eq!(scan(&fast, data, chunk), expected);
        }
    }
    let oversized = format!("Lab127-[0-9]{{{}6}}", "0".repeat(65536));
    for invalid in ["[", "Lab127-[0-9]{1025}", &oversized] {
        rules[127] = invalid;
        assert!(Policy::compile(&rules, &[]).is_err());
        assert!(Policy::compile_reference(&rules, &[]).is_err());
    }
}
