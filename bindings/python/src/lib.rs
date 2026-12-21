mod chat;
mod json_escape;
mod json_stream;
mod tool_arguments;

use pyo3::{
    exceptions::{PyRuntimeError, PyUnicodeDecodeError, PyValueError},
    marker::Ungil,
    prelude::*,
    types::{
        PyBytes, PyBytesMethods, PyDict, PyDictMethods, PyFloat, PyList, PyListMethods, PyString,
    },
};
use std::sync::Arc;
use streamredact::{CodeIndex as NativeIndex, CodeScan, Hit, Policy, Scan};

type CheckedArgs<'py> = (Bound<'py, PyDict>, Option<Bound<'py, PyList>>);
type HitTuple = (usize, usize, usize);

// Releasing and reacquiring the GIL dominates tiny fields with competing
// Python threads. Bound the inline work by the combined UTF-8 input size.
fn inspect_field<T: Ungil>(py: Python<'_>, size: usize, run: impl FnOnce() -> T + Ungil) -> T {
    if size <= 256 { run() } else { py.detach(run) }
}

// Small Chat tool arguments otherwise hand the GIL off twice in quick
// succession, once for raw inspection and once for decoded fields.
// Keep this bound local to tool arguments. Larger inputs still detach.
const INLINE_ARGUMENT: usize = 32 * 1024;

fn inspect_argument<T: Ungil>(py: Python<'_>, size: usize, run: impl FnOnce() -> T + Ungil) -> T {
    if size <= INLINE_ARGUMENT {
        run()
    } else {
        py.detach(run)
    }
}

fn hit_tuple(hit: Hit) -> HitTuple {
    (hit.rule, hit.start, hit.end)
}

/// Compile ASCII case-insensitive bounded patterns once. Optional proximity
/// entries are (first word, second word, maximum byte gap). Create a scan
/// or redactor per field. Presets follow custom patterns in rule order.
#[pyclass(frozen)]
struct Scanner(Arc<Policy>);

#[pymethods]
impl Scanner {
    #[new]
    #[pyo3(signature = (patterns=Vec::new(), proximity=Vec::new(), *, reference=false, luhn=None, presets=Vec::new()))]
    fn new(
        patterns: Vec<String>,
        proximity: Vec<(String, String, usize)>,
        reference: bool,
        luhn: Option<Vec<usize>>,
        presets: Vec<String>,
    ) -> PyResult<Self> {
        let patterns: Vec<_> = patterns.iter().map(String::as_str).collect();
        let proximity: Vec<_> = proximity
            .iter()
            .map(|(a, b, gap)| (a.as_str(), b.as_str(), *gap))
            .collect();
        let packs: Vec<_> = presets.iter().map(String::as_str).collect();
        let expanded = streamredact::presets::expand(&packs, &patterns)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        let mut indices = luhn.unwrap_or_default();
        if indices.iter().any(|&i| i >= patterns.len()) {
            return Err(PyValueError::new_err("invalid Luhn pattern index"));
        }
        indices.extend_from_slice(&expanded.luhn);
        let patterns = expanded.patterns();
        if reference && !indices.is_empty() {
            return Err(PyValueError::new_err(
                "Luhn validation requires the production matcher",
            ));
        }
        let policy = if reference {
            Policy::compile_reference(&patterns, &proximity)
        } else {
            Policy::compile_with_luhn(&patterns, &proximity, &indices)
        };
        policy
            .map(|policy| Self(Arc::new(policy)))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    /// Stream one document between blocking binary files. Returns fields and replacements.
    /// when is an optional (sibling key, required value, maximum object bytes).
    /// Errors can leave partial output. The caller owns and flushes the sink.
    #[pyo3(signature=(source,sink,paths,*,replacement="",when=None))]
    fn redact_json(
        &self,
        source: &Bound<'_, PyAny>,
        sink: &Bound<'_, PyAny>,
        paths: Vec<String>,
        replacement: &str,
        when: Option<(String, String, usize)>,
    ) -> PyResult<(u64, u64)> {
        let names: Vec<_> = paths.iter().map(String::as_str).collect();
        let mut plan = self
            .0
            .json_paths(&names, replacement)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        if let Some((key, value, limit)) = when {
            plan = plan
                .when_sibling_eq(&key, &value, limit)
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
        }
        json_stream::run(&plan, source, sink)
    }

    /// Reuse this compiled policy for one independent deletion stream.
    #[pyo3(signature=(*,replacement=None,count=false))]
    fn redactor(&self, replacement: Option<&[u8]>, count: bool) -> PyResult<Redactor> {
        let marker = replacement.unwrap_or_default();
        if marker.len() > 128 {
            return Err(PyValueError::new_err("replacement exceeds 128 bytes"));
        }
        let field = if marker.is_empty() && !count {
            Field::Delete(self.0.redactor_shared())
        } else {
            Field::Mark(self.0.replacer_shared(marker))
        };
        Ok(Redactor {
            field: Some(field),
            replacements: (count || !marker.is_empty()).then_some(0),
        })
    }

    /// Start an independent, incremental scan for one field.
    fn scan(&self) -> FieldScan {
        FieldScan(Some(ActiveScan::Rules(self.0.scan_shared())))
    }

    /// Inspect proposed fields in a single, ordered session.
    fn turn_scan(&self) -> TurnScan {
        TurnScan(self.0.turn_scan())
    }

    /// Inspect a plain-text Chat Completions JSON envelope as bytes arrive.
    fn chat_stream(&self) -> ChatStream {
        ChatStream(Some(chat::Chat::new(Arc::clone(&self.0))))
    }

    /// Preserve the Python reporter's fresh-field boundary at each restart.
    /// Overlapping groups belong to the streaming replacer, not this API.
    fn _mask_named(
        &self,
        py: Python<'_>,
        data: &Bound<'_, PyBytes>,
        markers: Vec<Bound<'_, PyBytes>>,
    ) -> PyResult<Option<(Vec<u8>, Vec<u8>)>> {
        self.mask_named::<true>(py, data.as_bytes(), markers)
    }

    /// Borrow Python UTF-8 and skip the audit list for the LiteLLM request path.
    fn _mask_gateway<'py>(
        &self,
        py: Python<'py>,
        text: &str,
        markers: Vec<Bound<'_, PyBytes>>,
    ) -> PyResult<Option<Bound<'py, PyString>>> {
        let Some((output, _)) = self.mask_named::<false>(py, text.as_bytes(), markers)? else {
            return Ok(None);
        };
        // Decode directly into the Python result, avoiding both an intermediate
        // bytes object and a second UTF-8 validation pass in Rust.
        match PyString::from_bytes(py, &output) {
            Ok(value) => Ok(Some(value)),
            Err(error) if error.is_instance_of::<PyUnicodeDecodeError>(py) => {
                // Preserve replacement decoding for partial UTF-8 matches.
                let repaired = String::from_utf8_lossy(&output);
                PyString::from_bytes(py, repaired.as_bytes()).map(Some)
            }
            Err(error) => Err(error),
        }
    }

    fn _blocked_tool_input(&self, py: Python<'_>, text: &str, probe: bool) -> bool {
        // A match ending before the cut has real right context even for
        // word boundaries. A miss or a hit touching the cut proves nothing.
        let bytes = text.as_bytes();
        if bytes.len() > INLINE_ARGUMENT
            && self
                .0
                .first_match(&bytes[..256])
                .is_some_and(|hit| hit.end < 256)
        {
            return true;
        }
        inspect_argument(py, text.len(), || {
            self.0.first_match(text.as_bytes()).is_some()
                || (probe && tool_arguments::blocked_prefix(&self.0, text))
        })
    }

    /// Keep decoded text in Rust until a full, bounded parse and policy
    /// check succeed. Return fields needing Python semantics separately.
    fn _inspect_tool_object<'py>(
        &self,
        py: Python<'py>,
        raw: &str,
    ) -> PyResult<Option<CheckedArgs<'py>>> {
        let fields = inspect_argument(py, raw.len(), || {
            let Some(object) = tool_arguments::scalar_object(raw) else {
                return Ok(None);
            };
            let wide = object.prefers_native_check();
            if wide && object.blocked(&self.0) {
                return Err(PyValueError::new_err("restricted field"));
            }
            Ok(Some((object, wide)))
        })?;
        let Some((object, wide)) = fields else {
            return Ok(None);
        };
        let pending = wide.then(|| PyList::empty(py));
        Ok(tool_dict(py, object, pending.as_ref())?.map(|dict| (dict, pending)))
    }

    fn _first_text(&self, py: Python<'_>, text: &str) -> Option<HitTuple> {
        inspect_field(py, text.len(), || {
            self.0.first_match(text.as_bytes()).map(hit_tuple)
        })
    }

    /// None requests full decoding. A recognized call returns zero or one rule.
    fn _tool_rules(&self, py: Python<'_>, name: &str, text: &str) -> Option<Vec<usize>> {
        inspect_field(py, name.len().saturating_add(text.len()), || {
            let first = |field: &str| self.0.first_match(field.as_bytes()).map(|hit| hit.rule);
            if let Some(rule) = first(name) {
                return Some(vec![rule]);
            }
            // Validate before checking the raw argument. Borrow unescaped spans
            // directly and reset boundary state between every key and value.
            let fields = tool_arguments::fields(text)?;
            let hit = first(text).or_else(|| fields.iter().find_map(|field| first(field)));
            Some(hit.into_iter().collect())
        })
    }

    /// LiteLLM handles raw text separately. Agent checks start with the raw
    /// spelling, even before fallback validation of duplicate object keys.
    #[pyo3(signature = (text, *, include_raw=false))]
    fn _result_rules(&self, py: Python<'_>, text: &str, include_raw: bool) -> Option<Vec<usize>> {
        inspect_field(py, text.len(), || {
            let body = tool_arguments::whitespace(text);
            if include_raw {
                if let Some(hit) = self.0.first_match(text.as_bytes()) {
                    return Some(vec![hit.rule]);
                }
                // Preserve the Unicode whitespace fallback for JSON-shaped fields.
                if !body.trim_start().starts_with(['{', '[', '"']) {
                    return Some(Vec::new());
                }
            }
            let fields = tool_arguments::result_fields(body)?;
            let hit = fields
                .iter()
                .find_map(|field| self.0.first_match(field.as_bytes()));
            Some(hit.into_iter().map(|m| m.rule).collect())
        })
    }

    /// Return strict UTF-8 text after replacement, or None for unchanged text.
    /// The host checks the result for residual and embedded matches.
    fn _mask_tool<'py>(
        &self,
        py: Python<'py>,
        text: &str,
    ) -> PyResult<Option<Bound<'py, PyString>>> {
        let raw = text.as_bytes();
        let run = || -> PyResult<Option<Vec<u8>>> {
            if self.0.first_match(raw).is_none() {
                return Ok(None);
            }
            let mut out = Vec::with_capacity(raw.len());
            self.0.replace_field(raw, b"[REDACTED]", &mut out)?;
            Ok(Some(out))
        };
        // Never release a partial UTF-8 character left by a byte rule.
        inspect_field(py, raw.len(), run)?
            .map(|bytes| PyString::from_bytes(py, &bytes))
            .transpose()
    }

    fn scan_chunks(&self, py: Python<'_>, chunks: Vec<Bound<'_, PyBytes>>) -> Option<HitTuple> {
        if let [field] = chunks.as_slice() {
            let raw = field.as_bytes();
            let run = || self.0.first_match(raw).map(hit_tuple);
            return inspect_field(py, raw.len(), run);
        }
        inspect_chunks(py, ActiveScan::Rules(self.0.scan()), chunks)
    }
}

impl Scanner {
    fn mask_named<const REPORT: bool>(
        &self,
        py: Python<'_>,
        input: &[u8],
        markers: Vec<Bound<'_, PyBytes>>,
    ) -> PyResult<Option<(Vec<u8>, Vec<u8>)>> {
        let markers: Vec<_> = markers.iter().map(|m| m.as_bytes()).collect();
        inspect_field(py, input.len(), || {
            let mut cursor = 0;
            let mut out = Vec::new();
            let mut ids = Vec::new();
            while cursor < input.len() {
                let Some(hit) = self.0.first_match(&input[cursor..]) else {
                    break;
                };
                let marker = markers
                    .get(hit.rule)
                    .ok_or_else(|| PyValueError::new_err("missing rule marker"))?;
                out.extend_from_slice(&input[cursor..cursor + hit.start]);
                out.extend_from_slice(marker);
                // Policy compilation caps the number of rules at 128.
                if REPORT {
                    ids.push(hit.rule as u8);
                }
                cursor += hit.end;
            }
            if cursor == 0 {
                return Ok(None);
            }
            out.extend_from_slice(&input[cursor..]);
            Ok(Some((out, ids)))
        })
    }
}

/// Bounded history of accepted fields. True means block the proposed field.
#[pyclass]
struct TurnScan(streamredact::TurnScan);

#[pymethods]
impl TurnScan {
    fn inspect(&mut self, py: Python<'_>, field: &Bound<'_, PyBytes>) -> bool {
        let bytes = field.as_bytes();
        py.detach(|| self.0.inspect(bytes))
    }

    #[getter]
    fn retained_bytes(&self) -> usize {
        self.0.retained_bytes()
    }
}

/// Local, immutable reference index for whitespace-insensitive code excerpts.
#[pyclass(frozen, module = "streamredact_native")]
struct CodeIndex(Arc<NativeIndex>);

#[pymethods]
impl CodeIndex {
    #[new]
    #[pyo3(signature = (sources, *, width = 64))]
    fn new(py: Python<'_>, sources: Vec<Bound<'_, PyBytes>>, width: usize) -> PyResult<Self> {
        let sources: Vec<_> = sources.iter().map(|s| s.as_bytes()).collect();
        py.detach(|| NativeIndex::compile(&sources, width))
            .map(|index| Self(Arc::new(index)))
            .map_err(|err| PyValueError::new_err(err.to_string()))
    }

    /// Heap storage owned by the index, excluding active scans and allocator overhead.
    #[getter]
    fn index_bytes(&self) -> usize {
        self.0.index_bytes()
    }

    /// Start a fresh code scan for one file or tool result.
    fn scan(&self) -> FieldScan {
        FieldScan(Some(ActiveScan::Code(self.0.scan_shared())))
    }

    /// Return (source_index, start_byte, exclusive_end_byte) or None.
    fn scan_chunks(&self, py: Python<'_>, chunks: Vec<Bound<'_, PyBytes>>) -> Option<HitTuple> {
        inspect_chunks(py, ActiveScan::Code(self.0.scan()), chunks)
    }
}

/// Optional token windows for consistently renamed code.
#[pyclass(frozen, module = "streamredact_native")]
struct RenameIndex(Arc<streamredact::RenameIndex>);

#[pymethods]
impl RenameIndex {
    #[new]
    #[pyo3(signature = (sources, *, tokens = 24))]
    fn new(py: Python<'_>, sources: Vec<Bound<'_, PyBytes>>, tokens: usize) -> PyResult<Self> {
        let sources: Vec<_> = sources.iter().map(|s| s.as_bytes()).collect();
        py.detach(|| streamredact::RenameIndex::compile(&sources, tokens))
            .map(|index| Self(Arc::new(index)))
            .map_err(|err| PyValueError::new_err(err.to_string()))
    }

    fn scan(&self) -> FieldScan {
        FieldScan(Some(ActiveScan::Rename(self.0.scan())))
    }

    fn scan_chunks(&self, py: Python<'_>, chunks: Vec<Bound<'_, PyBytes>>) -> Option<HitTuple> {
        inspect_chunks(py, ActiveScan::Rename(self.0.scan()), chunks)
    }
}

enum ActiveScan<'a> {
    Rename(streamredact::RenameScan),
    Rules(Scan<'a>),
    Code(CodeScan<'a>),
}

impl ActiveScan<'_> {
    fn push(&mut self, bytes: &[u8]) -> Option<Hit> {
        match self {
            Self::Rules(scan) => scan.push(bytes),
            Self::Code(scan) => scan.push(bytes),
            Self::Rename(scan) => scan.push(bytes),
        }
    }

    fn finish(self) -> Option<Hit> {
        match self {
            Self::Rules(scan) => scan.finish(),
            Self::Code(scan) => scan.finish(),
            Self::Rename(scan) => scan.finish(),
        }
    }
}

fn inspect_chunks(
    py: Python<'_>,
    mut scan: ActiveScan<'_>,
    chunks: Vec<Bound<'_, PyBytes>>,
) -> Option<HitTuple> {
    let chunks: Vec<_> = chunks.iter().map(|chunk| chunk.as_bytes()).collect();
    py.detach(move || {
        for chunk in chunks {
            if scan.push(chunk).is_some() {
                break;
            }
        }
        scan.finish().map(hit_tuple)
    })
}

/// Incremental scan for one field from Scanner.scan() or CodeIndex.scan().
#[pyclass(name = "Scan", module = "streamredact_native")]
struct FieldScan(Option<ActiveScan<'static>>);

#[pymethods]
impl FieldScan {
    /// Push immutable bytes. A hit is final. None is provisional until finish().
    fn push(&mut self, py: Python<'_>, chunk: &Bound<'_, PyBytes>) -> PyResult<Option<HitTuple>> {
        let scan = self.0.as_mut().ok_or_else(finished_scan)?;
        let bytes = chunk.as_bytes();
        Ok(py.detach(|| scan.push(bytes)).map(hit_tuple))
    }

    /// Finalize this field, return its first hit or None, and close the scan.
    fn finish(&mut self, py: Python<'_>) -> PyResult<Option<HitTuple>> {
        let scan = self.0.take().ok_or_else(finished_scan)?;
        Ok(py.detach(move || scan.finish()).map(hit_tuple))
    }
}

/// `finish` returns `allow`, `match` or `defer`. A deferred request must be
/// evaluated by the parsed pre-call inspector before forwarding it.
#[pyclass(module = "streamredact_native")]
struct ChatStream(Option<chat::Chat>);

#[pymethods]
impl ChatStream {
    fn push(&mut self, py: Python<'_>, chunk: &Bound<'_, PyBytes>) -> PyResult<()> {
        let chat = self.0.as_mut().ok_or_else(finished_scan)?;
        let bytes = chunk.as_bytes();
        py.detach(|| chat.push(bytes));
        Ok(())
    }

    fn finish(&mut self) -> PyResult<&'static str> {
        self.0
            .take()
            .map(chat::Chat::finish)
            .ok_or_else(finished_scan)
    }
}

enum Field {
    Delete(streamredact::StreamRedactor<Arc<Policy>>),
    Mark(streamredact::Replacer),
}

/// Filter one field of bytes. Default deletion joins the surrounding bytes.
/// Set replacement to a fixed bytes marker to mark overlapping groups once.
/// Set count=True to count deleted groups using the general matcher.
/// Keep every push result in order and finish exactly once.
#[pyclass(module = "streamredact_native")]
struct Redactor {
    field: Option<Field>,
    #[pyo3(get)]
    replacements: Option<u64>,
}

#[pymethods]
impl Redactor {
    #[new]
    #[pyo3(signature=(patterns=Vec::new(), *, presets=Vec::new(), replacement=None, count=false))]
    fn new(
        patterns: Vec<String>,
        presets: Vec<String>,
        replacement: Option<&[u8]>,
        count: bool,
    ) -> PyResult<Self> {
        if patterns.is_empty() && presets.is_empty() {
            return Err(PyValueError::new_err("expected patterns or presets"));
        }
        Scanner::new(patterns, vec![], false, None, presets)?.redactor(replacement, count)
    }

    /// Return settled bytes. Mutable buffers are copied before releasing the GIL.
    fn push<'py>(
        &mut self,
        py: Python<'py>,
        chunk: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let stream = self.field.as_mut().ok_or_else(finished_scan)?;
        let owned;
        let data = if let Ok(bytes) = chunk.cast::<PyBytes>() {
            bytes.as_bytes()
        } else {
            owned = py
                .import("builtins")?
                .getattr("memoryview")?
                .call1((chunk,))?
                .call_method0("tobytes")?;
            owned.cast::<PyBytes>()?.as_bytes()
        };
        let mut out = Vec::with_capacity(data.len());
        py.detach(|| match stream {
            Field::Delete(r) => r.push(data, &mut out),
            Field::Mark(r) => r.push(data, &mut out),
        })?;
        if let Field::Mark(r) = stream {
            self.replacements = Some(r.replacements());
        }
        Ok(PyBytes::new(py, &out))
    }

    /// Release the tail and permanently close this field.
    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let stream = self.field.take().ok_or_else(finished_scan)?;
        let mut out = Vec::new();
        self.replacements = py.detach(|| match stream {
            Field::Delete(r) => r.finish(&mut out).map(|()| None),
            Field::Mark(r) => r.finish(&mut out).map(Some),
        })?;
        Ok(PyBytes::new(py, &out))
    }
    #[getter]
    fn retained_bytes(&self) -> usize {
        match &self.field {
            Some(Field::Delete(r)) => r.retained_bytes(),
            Some(Field::Mark(r)) => r.retained_bytes(),
            None => 0,
        }
    }
}

fn finished_scan() -> PyErr {
    PyRuntimeError::new_err("scan has already finished")
}

/// Return a comparison-only NFKC view of a complete Unicode field.
#[pyfunction]
fn normalize_for_match(py: Python<'_>, text: &str) -> String {
    py.detach(|| streamredact::normalize_for_match(text))
}

/// Names of the built-in rule packs.
#[pyfunction]
fn preset_names() -> Vec<&'static str> {
    streamredact::presets::NAMES.to_vec()
}

/// Rules in a built-in pack as `(name, pattern, luhn)` tuples.
#[pyfunction]
fn preset_rules(name: &str) -> PyResult<Vec<(&'static str, &'static str, bool)>> {
    streamredact::presets::rules(name)
        .map(|rules| rules.iter().map(|r| (r.name, r.pattern, r.luhn)).collect())
        .ok_or_else(|| PyValueError::new_err("unknown preset name"))
}

/// Parse a bounded object of JSON scalars into a private, insertion-ordered dict.
#[pyfunction]
fn _tool_scalar_object<'py>(py: Python<'py>, text: &str) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Some(fields) = inspect_field(py, text.len(), || tool_arguments::scalar_object(text)) else {
        return Ok(None);
    };
    tool_dict(py, fields, None)
}

const TOOL_CHUNK: usize = 256 * 1024;

// CPython may widen and then resize an entire UTF-8 input when it
// encounters non-BMP text. Bound the intermediate allocations, then
// let str.join allocate the final Unicode representation at exact size.
fn tool_text<'py>(
    py: Python<'py>,
    value: std::borrow::Cow<'_, str>,
    pending: Option<&Bound<'py, PyList>>,
) -> PyResult<Bound<'py, PyString>> {
    let text = value.as_ref();
    let result = if text.len() > TOOL_CHUNK
        && matches!(value, std::borrow::Cow::Owned(_))
        && tool_arguments::wide_sample(text)
    {
        wide_text(py, text)?
    } else {
        PyString::from_bytes(py, text.as_bytes())?
    };
    if let Some(extra) = pending.filter(|_| tool_arguments::embedded(text)) {
        extra.append(&result)?;
    }
    Ok(result)
}

fn wide_text<'py>(py: Python<'py>, mut text: &str) -> PyResult<Bound<'py, PyString>> {
    let parts = PyList::empty(py);
    while text.len() > TOOL_CHUNK {
        let mut end = TOOL_CHUNK;
        while !text.is_char_boundary(end) {
            end -= 1;
        }
        parts.append(PyString::from_bytes(py, &text.as_bytes()[..end])?)?;
        text = &text[end..];
    }
    parts.append(PyString::from_bytes(py, text.as_bytes())?)?;
    Ok(PyString::new(py, "")
        .call_method1("join", (parts,))?
        .cast_into()?)
}

fn tool_dict<'py>(
    py: Python<'py>,
    fields: tool_arguments::ToolObject<'_>,
    pending: Option<&Bound<'py, PyList>>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let result = PyDict::new(py);
    use tool_arguments::Scalar;
    for (key, value) in fields.keys.into_iter().zip(fields.values) {
        // Keep exactly one Python copy of an embedded field, even when
        // the second-level JSON check has to run on the Python side.
        let key = tool_text(py, key, pending)?;
        match value {
            Scalar::Text(s) => result.set_item(key, tool_text(py, s, pending)?)?,
            Scalar::Int(number) => {
                if let Some(extra) = pending {
                    extra.append(number)?;
                }
                result.set_item(key, number)?;
            }
            Scalar::Decimal(token) => {
                let number = py.get_type::<PyFloat>().call1((token,))?;
                if !number.extract::<f64>()?.is_finite() {
                    return Ok(None);
                }
                if let Some(extra) = pending {
                    extra.append(&number)?;
                }
                result.set_item(key, number)?;
            }
            Scalar::Object(child) => {
                let Some(nested) = tool_dict(py, *child, pending)? else {
                    return Ok(None);
                };
                result.set_item(key, nested)?;
            }
            Scalar::Bool(flag) => result.set_item(key, flag)?,
            Scalar::Null => result.set_item(key, py.None())?,
        }
    }
    Ok(Some(result))
}

/// Ordered keys and values, or None when the full Python JSON decoder is needed.
#[pyfunction]
fn _tool_string_fields<'a>(
    py: Python<'_>,
    text: &'a str,
) -> Option<Vec<std::borrow::Cow<'a, str>>> {
    inspect_field(py, text.len(), || tool_arguments::fields(text))
}

#[pymodule]
fn streamredact_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(normalize_for_match, module)?)?;
    module.add_function(wrap_pyfunction!(_tool_scalar_object, module)?)?;
    module.add_function(wrap_pyfunction!(_tool_string_fields, module)?)?;
    module.add_function(wrap_pyfunction!(preset_names, module)?)?;
    module.add_function(wrap_pyfunction!(preset_rules, module)?)?;
    module.add_class::<Scanner>()?;
    module.add_class::<Redactor>()?;
    module.add_class::<TurnScan>()?;
    module.add_class::<CodeIndex>()?;
    module.add_class::<RenameIndex>()?;
    module.add_class::<FieldScan>()?;
    module.add_class::<ChatStream>()
}
