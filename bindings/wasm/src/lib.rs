//! Shared policy parser and field semantics for the WASM and native Go hosts.
#[cfg(feature = "native")]
mod native;
#[cfg(not(feature = "native"))]
mod wasm;

use serde::Deserialize;
use std::sync::Arc;
use streamredact::{CodeIndex, CodeScan, Hit, Policy, RenameIndex, RenameScan, Scan};

const CAP: usize = 65536;
const MAX_FIELD: usize = 16 * 1024 * 1024;

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields, default)]
struct Config {
    dlp_patterns: Vec<String>,
    dlp_presets: Vec<String>,
    dlp_proximity: Vec<(String, String, usize)>,
    dlp_luhn: Vec<usize>,
    dlp_code_sources: Vec<String>,
    dlp_code_width: Option<usize>,
    dlp_rename_tokens: Option<usize>,
}

struct Rules {
    patterns: Arc<Policy>,
    exact: Option<Arc<CodeIndex>>,
    renamed: Option<Arc<RenameIndex>>,
}

impl Rules {
    fn compile(bytes: &[u8]) -> Option<Self> {
        let config: Config = serde_json::from_slice(bytes).ok()?;
        let names: Vec<_> = config.dlp_presets.iter().map(String::as_str).collect();
        let own: Vec<_> = config.dlp_patterns.iter().map(String::as_str).collect();
        // Operator patterns keep their indices, so dlp_luhn still refers to them.
        let expanded =
            streamredact::presets::expand_with_luhn(&names, &own, &config.dlp_luhn).ok()?;
        let patterns = expanded.patterns();
        let pairs: Vec<_> = config
            .dlp_proximity
            .iter()
            .map(|(a, b, n)| (a.as_str(), b.as_str(), *n))
            .collect();
        let sources: Vec<_> = config
            .dlp_code_sources
            .iter()
            .map(String::as_bytes)
            .collect();
        if sources.is_empty()
            && (config.dlp_code_width.is_some()
                || config.dlp_rename_tokens.is_some()
                || (patterns.is_empty() && pairs.is_empty()))
        {
            return None;
        }
        let patterns = Arc::new(Policy::compile_with_luhn(&patterns, &pairs, &expanded.luhn).ok()?);
        let exact = if sources.is_empty() {
            None
        } else {
            Some(Arc::new(
                CodeIndex::compile(&sources, config.dlp_code_width.unwrap_or(64)).ok()?,
            ))
        };
        let renamed = match config.dlp_rename_tokens {
            Some(n) => Some(Arc::new(RenameIndex::compile(&sources, n).ok()?)),
            None => None,
        };
        Some(Self {
            patterns,
            exact,
            renamed,
        })
    }

    fn begin(&self) -> Field {
        Field {
            patterns: self.patterns.scan_shared(),
            exact: self.exact.as_ref().map(CodeIndex::scan_shared),
            renamed: self.renamed.as_ref().map(RenameIndex::scan),
            len: 0,
        }
    }
}

struct Field {
    patterns: Scan<'static>,
    exact: Option<CodeScan<'static>>,
    renamed: Option<RenameScan>,
    len: usize,
}

impl Field {
    // Both hosts check the block and field bounds before lending their bytes.
    fn push(&mut self, bytes: &[u8]) {
        self.len += bytes.len();
        self.patterns.push(bytes);
        if let Some(exact) = &mut self.exact {
            exact.push(bytes);
        }
        if let Some(rename) = &mut self.renamed {
            rename.push(bytes);
        }
    }

    fn finish(self) -> Option<(u32, Hit)> {
        [
            self.patterns.finish(),
            self.exact.and_then(CodeScan::finish),
            self.renamed.and_then(RenameScan::finish),
        ]
        .into_iter()
        .enumerate()
        .filter_map(|(family, hit)| hit.map(|h| (family as u32, h)))
        .min_by_key(|(family, h)| (h.start, *family, h.rule))
    }
}
