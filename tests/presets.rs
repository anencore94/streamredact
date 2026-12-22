//! Labeled synthetic samples for the built-in presets. All values are fake and
//! assembled at runtime so that repository secret scanners do not flag them.

use streamredact::{Policy, presets};

fn policy(names: &[&str]) -> (Policy, presets::Expanded) {
    let rules = presets::expand(names, &[]).unwrap();
    let policy = Policy::compile_with_luhn(&rules.patterns(), &[], &rules.luhn).unwrap();
    (policy, rules)
}

fn first(policy: &Policy, rules: &presets::Expanded, text: &[u8]) -> Option<String> {
    let mut scan = policy.scan();
    scan.push(text);
    scan.finish().map(|hit| rules.names[hit.rule].clone())
}

fn rep(c: char, n: usize) -> String {
    std::iter::repeat_n(c, n).collect()
}

fn secret_samples() -> Vec<(&'static str, String)> {
    vec![
        ("aws-access-key-id", format!("AKIA{}", "Q7ZK3M2PLX4WN8RT")),
        (
            "github-token",
            format!("ghp_{}", rep('a', 18) + &rep('7', 18)),
        ),
        (
            "github-fine-grained-token",
            format!("github_pat_{}", rep('B', 82)),
        ),
        ("gitlab-token", format!("glpat-{}", rep('x', 20))),
        (
            "slack-token",
            format!("xoxb-{}-{}", "123456789012", rep('k', 24)),
        ),
        (
            "slack-webhook",
            format!(
                "https://hooks.slack.com/services/T{}/B{}/{}",
                "ABCDEF123",
                "ZYXWVU987",
                rep('q', 24)
            ),
        ),
        ("openai-api-key", format!("sk-proj-{}", rep('A', 48))),
        (
            "anthropic-api-key",
            format!("sk-ant-api03-{}", rep('z', 93)),
        ),
        ("google-api-key", format!("AIza{}", rep('S', 35))),
        ("stripe-secret-key", format!("sk_live_{}", rep('4', 24))),
        ("huggingface-token", format!("hf_{}", rep('h', 34))),
        ("npm-token", format!("npm_{}", rep('n', 36))),
        (
            "private-key",
            format!("-----BEGIN {}PRIVATE KEY-----", "OPENSSH "),
        ),
        (
            "jwt",
            format!("eyJ{}.eyJ{}.{}", rep('a', 20), rep('b', 30), rep('c', 43)),
        ),
    ]
}

#[test]
fn every_secret_rule_matches_its_sample_in_context_and_at_every_split() {
    let (policy, rules) = policy(&["secrets"]);
    let samples = secret_samples();
    assert_eq!(samples.len(), presets::SECRETS.len(), "one sample per rule");
    for (name, value) in &samples {
        let text = format!("config:\n  token = \"{value}\"\n");
        let expected = format!("secrets/{name}");
        assert_eq!(
            first(&policy, &rules, text.as_bytes()),
            Some(expected.clone()),
            "{name}"
        );
        for split in 0..=text.len() {
            let mut scan = policy.scan();
            scan.push(&text.as_bytes()[..split]);
            scan.push(&text.as_bytes()[split..]);
            let hit = scan.finish().unwrap();
            assert_eq!(rules.names[hit.rule], expected, "{name} split at {split}");
        }
    }
}

#[test]
fn secret_rules_ignore_near_misses_and_ordinary_code() {
    let (policy, rules) = policy(&["secrets"]);
    let clean = [
        // Lower-case vendor prefixes and wrong lengths.
        format!("akia{}", rep('q', 16)),
        format!("AKIA{}", rep('Q', 15)),
        format!("ghp_{}", rep('a', 20)),
        format!("sk-{}", rep('a', 30)),
        "sk_test_4eC39HqLyjWDarjtT1zdp7dc".to_owned(),
        "-----BEGIN PUBLIC KEY-----".to_owned(),
        "eyJhbGciOi.not-a-token".to_owned(),
        "let api_key = std::env::var(\"OPENAI_API_KEY\")?;".to_owned(),
        "hf_hub_download(repo_id, filename)".to_owned(),
        "https://hooks.slack.com/services/".to_owned(),
    ];
    for text in clean {
        assert_eq!(first(&policy, &rules, text.as_bytes()), None, "{text}");
    }
}

#[test]
fn korean_personal_data_rules_match_formats_and_checksums() {
    let (policy, rules) = policy(&["pii-kr"]);
    let positive = [
        ("resident-registration-number", "주민번호: 900101-1234567"),
        ("resident-registration-number", "id=9001011234567"),
        ("mobile-phone", "연락처 010-1234-5678"),
        ("mobile-phone", "tel:01012345678"),
        ("driver-licence", "면허 11-23-456789-01"),
        // Synthetic Luhn-valid test numbers.
        ("payment-card", "카드 4111 1111 1111 1111"),
        ("payment-card", "5555-5555-5555-4444"),
    ];
    for (name, text) in positive {
        assert_eq!(
            first(&policy, &rules, text.as_bytes()),
            Some(format!("pii-kr/{name}")),
            "{text}"
        );
    }
    let negative = [
        "order 4111 1111 1111 1112", // Luhn failure
        "991399-1234567",            // month 13
        "900132-1234567",            // day 32
        "900101-9234567",            // invalid gender digit
        "02-1234-5678",              // landline
        "version 2026.12.11",
        "build 20261211123456",
    ];
    for text in negative {
        assert_eq!(first(&policy, &rules, text.as_bytes()), None, "{text}");
    }
}

#[test]
fn operator_patterns_come_first_and_presets_reject_bad_names() {
    let rules = presets::expand(&["secrets", "pii-kr"], &[r"\bDEMO-[0-9]{6}\b"]).unwrap();
    assert_eq!(rules.names[0], "pattern/0");
    assert_eq!(rules.names[1], "secrets/aws-access-key-id");
    assert_eq!(
        rules.sources.len(),
        1 + presets::SECRETS.len() + presets::PII_KR.len()
    );
    assert_eq!(rules.luhn, vec![rules.sources.len() - 1]);
    let policy = Policy::compile_with_luhn(&rules.patterns(), &[], &rules.luhn).unwrap();
    let mut scan = policy.scan();
    scan.push(concat!("DEMO-123456 AKIA", "Q7ZK3M2PLX4WN8RT").as_bytes());
    assert_eq!(scan.finish().unwrap().rule, 0);

    assert!(presets::expand(&["nope"], &[]).is_err());
    assert!(presets::expand(&["secrets", "secrets"], &[]).is_err());
    for name in presets::NAMES {
        assert!(presets::rules(name).is_some());
    }
}

fn global_samples() -> Vec<(&'static str, String)> {
    vec![
        ("email", "alice.smith+tag@sub.example.co.kr".to_owned()),
        ("iban", "DE89 3704 0044 0532 0130 00".to_owned()),
        ("iban", format!("GB82{}", "WEST12345698765432")),
        ("international-phone", "+1 415 555 2671".to_owned()),
        ("international-phone", "0033 1 42 68 53 00".to_owned()),
    ]
}

fn finance_samples() -> Vec<(&'static str, String)> {
    vec![
        (
            "bank-account-number",
            "account number: 001234567890".to_owned(),
        ),
        ("bank-account-number", "Bank Account # 1234-5678".to_owned()),
        ("routing-number", "routing number: 021000021".to_owned()),
        ("sort-code", "sort code 12-34-56".to_owned()),
        ("swift-bic", "SWIFT/BIC: DEUTDEFF500".to_owned()),
        ("payment-card", "card 4111 1111 1111 1111".to_owned()),
    ]
}

#[test]
fn global_and_finance_rules_match_in_context_and_at_every_split() {
    for (pack, expected_pack, samples) in [
        ("pii-global", presets::PII_GLOBAL, global_samples()),
        ("finance", presets::FINANCE, finance_samples()),
    ] {
        let (policy, rules) = policy(&[pack]);
        for (name, value) in &samples {
            let text = format!("field: \"{value}\"\n");
            let expected = format!("{pack}/{name}");
            assert_eq!(
                first(&policy, &rules, text.as_bytes()),
                Some(expected.clone()),
                "{pack}/{name}"
            );
            for split in 0..=text.len() {
                let mut scan = policy.scan();
                scan.push(&text.as_bytes()[..split]);
                scan.push(&text.as_bytes()[split..]);
                let hit = scan.finish().unwrap();
                assert_eq!(
                    rules.names[hit.rule], expected,
                    "{pack}/{name} split at {split}"
                );
            }
        }
        let names: Vec<_> = expected_pack.iter().map(|r| r.name).collect();
        for sample in &samples {
            assert!(names.contains(&sample.0), "unexpected sample {}", sample.0);
        }
        for name in names {
            assert!(
                samples.iter().any(|(sample, _)| *sample == name),
                "{pack}/{name} has no sample"
            );
        }
    }
}

#[test]
fn global_rules_ignore_near_misses_and_overlong_inputs() {
    let (policy, rules) = policy(&["pii-global"]);
    let clean = [
        "not-an-email".to_owned(),
        "user@localhost".to_owned(),
        "user@example.c".to_owned(),
        format!("{}@example.com", rep('a', 65)),
        format!("user@{}.com", rep('b', 64)),
        "DE893704004405".to_owned(), // 14 characters, below IBAN minimum
        format!("DE89{}", rep('1', 31)), // 35 characters, above IBAN maximum
        "ZZ82WEST12345698765432".to_owned(), // not an IBAN country
        "+0123456789".to_owned(),    // country code cannot start with zero
        "+1 23456".to_owned(),       // too few digits
        format!("+1{}", rep('2', 15)), // 16 digits, above E.164 maximum
        "415-555-2671".to_owned(),   // no international prefix
    ];
    for text in clean {
        assert_eq!(first(&policy, &rules, text.as_bytes()), None, "{text}");
    }
    let positive = [
        "tel +82 10-1234-5678",
        "iban: gb82 west 1234 5698 7654 32",
        "mail <Alice.Smith@Example.COM>",
    ];
    for text in positive {
        assert!(first(&policy, &rules, text.as_bytes()).is_some(), "{text}");
    }
}

#[test]
fn finance_rules_require_labels_and_valid_luhn() {
    let (policy, rules) = policy(&["finance"]);
    let clean = [
        "order 001234567890",
        "12-34-56",
        "DEUTDEFF500",
        "account 12345",
        "account number: 111111111111111111",
        "routing number: 0210000210",
        "sort code 12-34-567",
        "SWIFT/BIC: DEUTDEFF50",
        "card 4111 1111 1111 1112", // Luhn failure
        "account balance: 5000000",
    ];
    for text in clean {
        assert_eq!(first(&policy, &rules, text.as_bytes()), None, "{text}");
    }
    let positive = [
        ("bank-account-number", "acct 12345678901234567"),
        ("routing-number", "ABA routing no. 021000021"),
        ("sort-code", "Sort Code: 123456"),
        ("swift-bic", "bic code DEUTDEFF"),
        ("payment-card", "5555-5555-5555-4444"),
    ];
    for (name, text) in positive {
        assert_eq!(
            first(&policy, &rules, text.as_bytes()),
            Some(format!("finance/{name}")),
            "{text}"
        );
    }
}

#[test]
fn escaped_forms_do_not_match_without_decoding() {
    let (policy, rules) = policy(&["pii-global", "finance"]);
    let literal = [
        r#"{"email":"alice@example.com"}"#,
        r#"{"iban":"GB82WEST12345698765432"}"#,
        r#"{"phone":"+1 415 555 2671"}"#,
        r#"{"account":"account number: 123456789"}"#,
    ];
    for text in literal {
        assert!(first(&policy, &rules, text.as_bytes()).is_some(), "{text}");
    }
    let escaped = [
        r#"{"email":"alice\u0040example.com"}"#,
        r#"{"email":"alice\@example.com"}"#,
        r#"{"iban":"GB82\u0057EST12345698765432"}"#,
        r#"{"phone":"\u002b1 415 555 2671"}"#,
        r#"{"account":"account\u0020number: 123456789"}"#,
        r#"{"account":"acct\u003a123456789"}"#,
    ];
    for text in escaped {
        assert_eq!(first(&policy, &rules, text.as_bytes()), None, "{text}");
    }
}

#[test]
fn new_presets_match_between_combined_reference_and_single_rule_policies() {
    let all = presets::expand(&["pii-global", "finance"], &[]).unwrap();
    let combined = Policy::compile_with_luhn(&all.patterns(), &[], &all.luhn).unwrap();
    for (pack, samples) in [
        ("pii-global", global_samples()),
        ("finance", finance_samples()),
    ] {
        let (single, single_rules) = policy(&[pack]);
        for (name, value) in &samples {
            let text = format!("prefix {value} suffix").into_bytes();
            let expected_name = format!("{pack}/{name}");
            let single_hit = first(&single, &single_rules, &text).unwrap();
            assert_eq!(single_hit, expected_name);
            let combined_hit = first(&combined, &all, &text).unwrap();
            assert_eq!(combined_hit, expected_name);
        }
    }
    let luhn_rules: Vec<_> = all
        .sources
        .iter()
        .enumerate()
        .filter(|(index, _)| !all.luhn.contains(index))
        .map(|(_, source)| source.as_str())
        .collect();
    let combined = Policy::compile(&luhn_rules, &[]).unwrap();
    let reference = Policy::compile_reference(&luhn_rules, &[]).unwrap();
    for text in [
        "mail alice@example.com",
        "iban DE89 3704 0044 0532 0130 00",
        "tel +1 415 555 2671",
        "account number: 001234567890",
        "SWIFT/BIC: DEUTDEFF500",
        "not an email user@localhost",
        "escaped alice\\@example.com",
    ] {
        assert_eq!(
            first(&combined, &all, text.as_bytes()),
            first(&reference, &all, text.as_bytes()),
            "{text}"
        );
    }
}

#[test]
fn every_preset_compiles_alone_with_the_combined_and_reference_matchers() {
    for name in presets::NAMES {
        let pack = presets::rules(name).unwrap();
        for rule in pack {
            Policy::compile_reference(&[rule.pattern], &[])
                .unwrap_or_else(|e| panic!("{name}/{}: {e}", rule.name));
        }
        let rules = presets::expand(&[name], &[]).unwrap();
        Policy::compile_with_luhn(&rules.patterns(), &[], &rules.luhn).unwrap();
    }
}

#[test]
fn shared_checksum_is_reported_once() {
    for names in [["pii-kr", "finance"], ["finance", "pii-kr"]] {
        let (p, rules) = policy(&names);
        assert_eq!(rules.luhn.len(), 1);
        assert_eq!(
            first(&p, &rules, b"4111 1111 1111 1111"),
            Some(format!("{}/payment-card", names[0]))
        );
    }
}

#[test]
fn operator_card_check_precedes_either_pack() {
    let card = presets::FINANCE.iter().find(|rule| rule.luhn).unwrap();
    let rules = presets::expand_with_luhn(&["finance", "pii-kr"], &[card.pattern], &[0]).unwrap();
    assert_eq!(rules.luhn, [0]);
    assert_eq!(
        rules
            .sources
            .iter()
            .filter(|s| s.as_str() == card.pattern)
            .count(),
        1
    );
    assert!(presets::expand_with_luhn(&["finance"], &[], &[0]).is_err());
}
