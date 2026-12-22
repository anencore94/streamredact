//! Deterministic randomized properties. Each case is reproducible from its
//! seed, printed on failure. Set `STREAMREDACT_PROPERTY_CASES` to run longer.

use streamredact::{Hit, Policy, presets};

/// SplitMix64: small, dependency-free and reproducible across platforms.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }
    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

const FRAGMENTS: &[&[u8]] = &[
    b"DEMO-",
    b"123456",
    b"account",
    b"transfer",
    b" ",
    b"\n",
    b"-",
    b"_",
    b".",
    b"AKIA",
    b"Q7ZK3M2PLX4WN8RT",
    b"ghp_",
    b"aaaaaaaaaaaaaaaaaa",
    b"777777777777777777",
    b"sk-proj-",
    b"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    b"eyJ",
    b"hf_",
    b"4111",
    b"1111",
    b"010",
    b"1234",
    b"5678",
    b"900101",
    b"1234567",
    b"\xff",
    b"\xc3\xa9",
    b"-----BEGIN ",
    b"PRIVATE KEY-----",
    b"xoxb-",
    b"glpat-",
    b"AIza",
    b"\"",
    b"\\u0041",
    // Complete positives so that matches, ties and overlaps occur often.
    b"DEMO-123456",
    b"account transfer",
    b"transfer, account",
    concat!("AKIA", "Q7ZK3M2PLX4WN8RT").as_bytes(),
    b"A1234",
    b"A9",
    b"010-1234-5678",
    b"900101-1234567",
    b"4111 1111 1111 1111",
    b"alice@example.com",
    b"alice\\@example.com",
    b"GB82WEST12345698765432",
    b"DE89 3704 0044 0532 0130 00",
    b"+1 415 555 2671",
    b"+44 20 7946 0958",
    b"account number: 001234567890",
    b"routing number: 021000021",
    b"SWIFT/BIC: DEUTDEFF500",
];

fn text(rng: &mut Rng) -> Vec<u8> {
    let mut out = Vec::new();
    for _ in 0..rng.below(40) {
        if rng.below(4) == 0 {
            out.push(rng.below(256) as u8);
        } else {
            out.extend_from_slice(FRAGMENTS[rng.below(FRAGMENTS.len())]);
        }
    }
    out
}

fn single(policy: &Policy, bytes: &[u8]) -> Option<Hit> {
    let mut scan = policy.scan();
    scan.push(bytes);
    scan.finish()
}

fn chunked(policy: &Policy, bytes: &[u8], rng: &mut Rng) -> Option<Hit> {
    let mut scan = policy.scan();
    let mut from = 0;
    let mut early = None;
    while from < bytes.len() {
        let to = (from + 1 + rng.below(9)).min(bytes.len());
        let pushed = scan.push(&bytes[from..to]);
        // A final early hit must not change once more input arrives.
        if early.is_none() {
            early = pushed;
        }
        from = to;
    }
    let done = scan.finish();
    if let Some(hit) = early {
        assert_eq!(done, Some(hit), "early hit changed at finish");
    }
    done
}

fn cases() -> u64 {
    std::env::var("STREAMREDACT_PROPERTY_CASES")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(4_000)
}

type Pair = (&'static str, &'static str, usize);
type Case = (String, Vec<String>, Vec<Pair>);

fn policies() -> Vec<Case> {
    let all = presets::expand(
        &["secrets", "pii-kr", "pii-global", "finance"],
        &[r"\bDEMO-[0-9]{6}\b"],
    )
    .unwrap();
    // The reference matcher has no checksum support, so drop Luhn rules from
    // the differential set. Checksum behavior has its own split test below.
    let no_luhn: Vec<String> = all
        .sources
        .iter()
        .enumerate()
        .filter(|(i, _)| !all.luhn.contains(i))
        .map(|(_, s)| s.clone())
        .collect();
    vec![
        (
            "operator".into(),
            vec![r"\bDEMO-[0-9]{6}\b".into()],
            vec![("account", "transfer", 12)],
        ),
        ("presets".into(), no_luhn, vec![("account", "transfer", 3)]),
        (
            "overlapping".into(),
            vec![
                r"\bA[0-9]{1,4}\b".into(),
                r"A[0-9]".into(),
                r"[0-9]{4}".into(),
            ],
            vec![],
        ),
    ]
}

#[test]
fn chunking_never_changes_the_verdict_and_fast_paths_match_the_reference() {
    for (label, patterns, proximity) in policies() {
        let sources: Vec<&str> = patterns.iter().map(String::as_str).collect();
        let fast = Policy::compile(&sources, &proximity).unwrap();
        let reference = Policy::compile_reference(&sources, &proximity).unwrap();
        let mut hits = 0u64;
        for seed in 0..cases() {
            let mut rng = Rng(seed ^ 0x5eed);
            let bytes = text(&mut rng);
            let expected = single(&reference, &bytes);
            assert_eq!(
                single(&fast, &bytes),
                expected,
                "{label} seed {seed}: fast vs reference"
            );
            assert_eq!(
                chunked(&fast, &bytes, &mut rng),
                expected,
                "{label} seed {seed}: chunked"
            );
            if let Some(hit) = expected {
                hits += 1;
                assert!(
                    hit.start < hit.end && hit.end <= bytes.len(),
                    "{label} seed {seed}: range"
                );
                let alone = Policy::compile_reference(
                    &[sources.get(hit.rule).copied().unwrap_or(r"\b")],
                    &[],
                );
                if let (Some(_), Ok(rule)) = (sources.get(hit.rule), alone) {
                    // The reported bytes alone must satisfy the rule that fired.
                    assert!(
                        single(&rule, &bytes[hit.start..hit.end]).is_some(),
                        "{label} seed {seed}: evidence"
                    );
                }
            }
        }
        // The generator must exercise matches, not only clean input.
        assert!(hits * 20 > cases(), "{label}: only {hits} matching cases");
    }
}

#[test]
fn checksum_rules_are_split_invariant() {
    let rules = presets::expand(&["pii-kr", "finance"], &[]).unwrap();
    let policy = Policy::compile_with_luhn(&rules.patterns(), &[], &rules.luhn).unwrap();
    for seed in 0..cases() {
        let mut rng = Rng(seed ^ 0xc4ec);
        let bytes = text(&mut rng);
        let expected = single(&policy, &bytes);
        assert_eq!(chunked(&policy, &bytes, &mut rng), expected, "seed {seed}");
    }
}
