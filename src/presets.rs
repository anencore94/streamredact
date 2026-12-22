//! Built-in rule packs for common credentials, Korean and global personal
//! data, and financial identifiers.
//!
//! A preset is an ordinary list of bounded regexes. Expand it with
//! [`expand`] and compile the result with [`crate::Policy::compile_with_luhn`],
//! or let a binding do the same from a `dlp_presets` policy field. Presets use
//! the same limits as operator rules, so they run on every binding and in
//! every chunking of the input.
//!
//! The patterns favor precision: credential rules anchor on vendor prefixes
//! and exact lengths, and card numbers require a Luhn checksum. They cannot
//! recognize every format, and a format change by a vendor can cause misses.
//! Measure both directions on representative traffic before enforcing them.
//!
//! ```
//! use streamredact::{Policy, presets};
//!
//! let rules = presets::expand(&["secrets"], &[])?;
//! let policy = Policy::compile_with_luhn(&rules.patterns(), &[], &rules.luhn)?;
//! let mut scan = policy.scan();
//! scan.push(concat!("key=AKIA", "ABCDEFGHIJKLMNOP").as_bytes());
//! let hit = scan.finish().unwrap();
//! assert_eq!(rules.names[hit.rule], "secrets/aws-access-key-id");
//! # Ok::<(), streamredact::PolicyError>(())
//! ```

use crate::PolicyError;

/// One named rule in a preset.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PresetRule {
    /// Stable identifier, reported as `<preset>/<rule>`.
    pub name: &'static str,
    /// Bounded byte regex. Case-sensitive sections use an inline `(?-i:...)` group.
    pub pattern: &'static str,
    /// Require a Luhn checksum on the complete match.
    pub luhn: bool,
}

const fn rule(name: &'static str, pattern: &'static str) -> PresetRule {
    PresetRule {
        name,
        pattern,
        luhn: false,
    }
}

/// Vendor-prefixed API keys, tokens and private key headers.
pub const SECRETS: &[PresetRule] = &[
    rule(
        "aws-access-key-id",
        r"\b(?-i:(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16})\b",
    ),
    rule("github-token", r"\b(?-i:gh[pousr]_[A-Za-z0-9]{36,251})\b"),
    rule(
        "github-fine-grained-token",
        r"\b(?-i:github_pat_[A-Za-z0-9_]{82})\b",
    ),
    rule("gitlab-token", r"\b(?-i:glpat-[A-Za-z0-9_-]{20})"),
    rule(
        "slack-token",
        r"\b(?-i:xox[abposr]-[0-9]{8,13}-[A-Za-z0-9-]{8,80})",
    ),
    rule(
        "slack-webhook",
        r"(?-i:https://hooks\.slack\.com/services/T[A-Z0-9]{8,12}/B[A-Z0-9]{8,12}/[A-Za-z0-9]{24})",
    ),
    rule(
        "openai-api-key",
        r"\b(?-i:sk-(?:(?:proj|svcacct|admin)-[A-Za-z0-9_-]{40,200}|[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}))",
    ),
    rule(
        "anthropic-api-key",
        r"\b(?-i:sk-ant-(?:api|admin)[0-9]{2}-[A-Za-z0-9_-]{80,120})",
    ),
    rule("google-api-key", r"\b(?-i:AIza[0-9A-Za-z_-]{35})"),
    rule(
        "stripe-secret-key",
        r"\b(?-i:(?:sk|rk)_live_[A-Za-z0-9]{24,99})\b",
    ),
    rule("huggingface-token", r"\b(?-i:hf_[A-Za-z]{34})\b"),
    rule("npm-token", r"\b(?-i:npm_[A-Za-z0-9]{36})\b"),
    rule(
        "private-key",
        r"(?-i:-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----)",
    ),
    rule(
        "jwt",
        r"\b(?-i:eyJ[A-Za-z0-9_-]{8,300}\.eyJ[A-Za-z0-9_-]{8,300}\.[A-Za-z0-9_-]{16,300})",
    ),
];

/// Korean resident registration, phone, driver licence and payment card numbers.
pub const PII_KR: &[PresetRule] = &[
    rule(
        "resident-registration-number",
        r"\b[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])-?[1-8][0-9]{6}\b",
    ),
    rule(
        "mobile-phone",
        r"\b01[016789][ -]?[0-9]{3,4}[ -]?[0-9]{4}\b",
    ),
    rule(
        "driver-licence",
        r"\b(?:1[1-9]|2[0-8])-[0-9]{2}-[0-9]{6}-[0-9]{2}\b",
    ),
    PresetRule {
        name: "payment-card",
        pattern: r"\b[0-9](?:[ -]?[0-9]){12,18}\b",
        luhn: true,
    },
];

/// Global personal data: email, IBAN and international phone numbers.
pub const PII_GLOBAL: &[PresetRule] = &[
    rule(
        "email",
        r"\b[A-Za-z0-9](?:[A-Za-z0-9._%+-]{0,62}[A-Za-z0-9])?@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.){1,10}[A-Za-z]{2,24}\b",
    ),
    rule(
        "iban",
        r"\b(?:A[DELTZ]|B[AEGHRY]|C[HRYZ]|D[EKO]|E[EGS]|F[IOR]|G[BEILRT]|H[NRU]|I[ELQST]|JO|K[WZ]|L[BCITUVY]|M[CDEKNRTU]|N[ILO]|OM|P[KLST]|QA|R[OS]|S[ACDEIKMOTV]|T[LNR]|UA|V[AG]|XK)[0-9]{2}(?:[ -]?[A-Z0-9]){11,30}\b",
    ),
    rule(
        "international-phone",
        r"(?:\+[1-9]|\b00[1-9])(?:[ .-]?[0-9]){6,14}\b",
    ),
];

/// Financial identifiers: labeled bank details and Luhn-checked payment cards.
pub const FINANCE: &[PresetRule] = &[
    rule(
        "bank-account-number",
        r"\b(?:bank[ \t]{1,8})?(?:account|acct)(?:[ \t]{1,8}(?:number|num|no\.?))?(?:[ \t]{0,8}[:=#][ \t]{0,8}|[ \t]{1,8})(?:[0-9][ -]?){5,16}[0-9]\b",
    ),
    rule(
        "routing-number",
        r"\b(?:(?:aba|ach)[ \t]{1,8}routing|routing|transit)(?:[ \t]{1,8}(?:number|num|no\.?))?(?:[ \t]{0,8}[:=#][ \t]{0,8}|[ \t]{1,8})[0-9]{9}\b",
    ),
    rule(
        "sort-code",
        r"\bsort[ \t]{1,8}code(?:[ \t]{1,8}(?:number|num|no\.?))?(?:[ \t]{0,8}[:=#][ \t]{0,8}|[ \t]{1,8})[0-9]{2}[- ]?[0-9]{2}[- ]?[0-9]{2}\b",
    ),
    rule(
        "swift-bic",
        r"\b(?:swift(?:[ \t]{0,8}/[ \t]{0,8}bic)?|bic)(?:[ \t]{1,8}code)?(?:[ \t]{0,8}[:=#][ \t]{0,8}|[ \t]{1,8})[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}(?:[A-Z0-9]{3})?\b",
    ),
    PresetRule {
        name: "payment-card",
        pattern: r"\b[0-9](?:[ -]?[0-9]){12,18}\b",
        luhn: true,
    },
];

/// Names accepted by [`rules`] and [`expand`].
pub const NAMES: &[&str] = &["secrets", "pii-kr", "pii-global", "finance"];

/// Return the rules in a named preset.
pub fn rules(name: &str) -> Option<&'static [PresetRule]> {
    match name {
        "secrets" => Some(SECRETS),
        "pii-kr" => Some(PII_KR),
        "pii-global" => Some(PII_GLOBAL),
        "finance" => Some(FINANCE),
        _ => None,
    }
}

/// Operator patterns followed by expanded preset rules, ready to compile.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Expanded {
    /// Regex sources in rule order.
    pub sources: Vec<String>,
    /// Report name for each regex, in the same order. Operator patterns are `pattern/<index>`.
    pub names: Vec<String>,
    /// Zero-based regex indices that require a Luhn checksum.
    pub luhn: Vec<usize>,
}

impl Expanded {
    /// Borrow the sources for [`crate::Policy::compile_with_luhn`].
    pub fn patterns(&self) -> Vec<&str> {
        self.sources.iter().map(String::as_str).collect()
    }
}

/// Place operator patterns first, then the rules of each named preset.
///
/// Rule order decides ties at the same start offset, so operator rules win.
/// Unknown or repeated preset names are rejected.
pub fn expand(presets: &[&str], patterns: &[&str]) -> Result<Expanded, PolicyError> {
    expand_with_luhn(presets, patterns, &[])
}

/// Expand presets after operator patterns with explicit Luhn indices.
/// An equivalent checked operator rule takes precedence over a preset copy.
pub fn expand_with_luhn(
    presets: &[&str],
    patterns: &[&str],
    luhn: &[usize],
) -> Result<Expanded, PolicyError> {
    if luhn.iter().any(|&index| index >= patterns.len()) {
        return Err(PolicyError("invalid operator checksum index"));
    }
    let mut out = Expanded {
        luhn: luhn.to_vec(),
        ..Default::default()
    };
    for (index, pattern) in patterns.iter().enumerate() {
        out.sources.push((*pattern).to_owned());
        out.names.push(format!("pattern/{index}"));
    }
    for (position, name) in presets.iter().enumerate() {
        if presets[..position].contains(name) {
            return Err(PolicyError("duplicate preset name"));
        }
        let pack = rules(name).ok_or(PolicyError("unknown preset name"))?;
        for rule in pack {
            // The Korean and finance packs share a checksum rule. Keep
            // operator indices intact and report the first selected pack.
            if out
                .luhn
                .iter()
                .any(|&i| rule.luhn && out.sources[i] == rule.pattern)
            {
                continue;
            }
            if rule.luhn {
                out.luhn.push(out.sources.len());
            }
            out.sources.push(rule.pattern.to_owned());
            out.names.push(format!("{name}/{}", rule.name));
        }
    }
    Ok(out)
}

impl crate::Policy {
    /// Compile expanded rules including checksum indices in their original order.
    pub fn from_rules(rules: &Expanded) -> Result<Self, PolicyError> {
        Self::compile_with_luhn(&rules.patterns(), &[], &rules.luhn)
    }
}
