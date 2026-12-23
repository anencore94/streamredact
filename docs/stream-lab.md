# Replay a split match in your browser

**[Open the interactive lab](https://anencore94.github.io/streamredact/)** in a browser with JavaScript and WebAssembly SIMD. No installation, API key or account required. The engine runs in the tab. Use synthetic data only. The Python example includes whatever you enter.

| Start with | Try this | Expected result |
| --- | --- | --- |
| Log line | Set 8 bytes per read and replay | The ID crosses reads 3 and 4. The lab sends 31 of 42 bytes. |
| Log line | Select **Replace** and try 1 byte per read | The output contains `customer=[ID]` and sends 35 bytes. |
| Model reply | Step through the 4-byte reads | The decoded text becomes `Your case  is open.` |
| Block request | Change the final digit to X | A match sends zero bytes. The near miss sends the complete field after inspection. |

**Replace** uses the Rust streaming replacer. Each group of overlapping matches becomes one `[ID]`. A short match can grow the output. The [browser test](../examples/stream-lab/check.mjs) compares the generated Python example at all six read sizes. Use **Block** if denial must send zero bytes.

## Match a specific value without writing a regex

Check **Match exact text (case-sensitive)**, enter `A.+[1] a.+[1]` as the input and `A.+[1]` as the exact text. Choose **Replace** and one byte per read. The result is `[ID] a.+[1]`. **Block** sends zero bytes. Remove the uppercase value and the lowercase one passes through unchanged.

Enter one line of 1 to 256 UTF-8 bytes. Spaces count. Matching compares UTF-8 bytes, so composed and decomposed accents can differ. Overlapping matches share one marker. For example, replacing `aba` in `ababaaba` gives `[ID][ID]`. The generated Python rule encodes punctuation and non-ASCII bytes so the same Rust matcher treats them literally. Switching examples restores regex mode.

## Controls

Use the first three links to jump to **Settings**, **Output** or **Python**. Press **Enter** on a link, then **Tab** to reach the first available control in that section. On a phone, tap **Python** to reach the generated snippet without scrolling through the replay. **Back to settings** returns to the examples without resetting your input.

The lab follows your browser’s default text size. With larger text on a narrow screen, the controls stack vertically. Browsers that support automatic textarea sizing show up to six lines before the input scrolls. The [browser tests](../examples/stream-lab/check.mjs) check a doubled root font size and horizontal overflow at each viewport.

For a long field, **Replay** groups reads to finish quickly. Check **One read per second** to see every read, then press **Replay** or **Resume**. Changing speed pauses at the current step. The final flush takes one more step. Speed only affects the display. It stays selected when you switch examples.

Choose a preset to reset the input, rule, read size and mode. To step manually, focus the slider and use **Home**, **Left**, **Right** and **End**, or press **Previous** and **Next**. Press **Pause** or **Escape** to stop playback. Leaving the tab also pauses it. The last step calls `finish()`. A screen reader can announce the current position and byte counts. Retained bytes include left context used by the matcher.

Long lines wrap on screen. Copying preserves Python indentation and the original line breaks. Choose **Copy code** to reproduce the complete run in Python, even if playback is paused. If your browser blocks clipboard access, the lab selects the code for manual copying. In a fresh Python 3.10+ virtual environment, run `python -m pip install streamredact`, save the example as `demo.py` and run `python demo.py`. The Block example uses an in-memory list as a recording sink.

The lab holds the entire input and trace for replay. The retained counter describes the engine in Remove and Replace modes and the simulated host buffer in Block mode. Keep input within 4,096 UTF-8 bytes. Enter the regex on one line using at most 256 Unicode code points. To match a line break, type `\n`. If you paste a longer or multiline rule, the lab preserves it for editing and stops the preview. Invalid rules and oversized inputs clear the results and disable copying.

[![Byte lab displaying an ID removed across two reads](stream-lab.png)](https://anencore94.github.io/streamredact/)

## Inspect a split UTF-8 character

Select **Log line**, enter `한🙂 DEMO-123456!` and set one byte per read. In text view a partial character may look like `�`. Toggle **Show hex bytes** to inspect the actual bytes at the current step. The first three reads are `ed`, `95`, `9c` for `한`. At the final step Remove delivers `한🙂 !` and Block sends zero bytes. The [browser test](../examples/stream-lab/check.mjs) also verifies that a leading UTF-8 byte order mark survives, that the Python snippet stays unchanged, and that keyboard focus stays on the step buttons at either end.

## Offline use

Download the [0.4.0 offline demo](https://github.com/anencore94/streamredact/releases/download/v0.4.0/stream-lab.html) or save the live page as HTML source with `curl -fL https://anencore94.github.io/streamredact/ -o stream-lab.html` and open it locally. The [original 0.2.1 offline release](https://github.com/anencore94/streamredact/releases/download/v0.2.1/stream-lab.html) supports the slider and both actions. It predates the scenario buttons and Python generator.

The display decodes arbitrary bytes for readability. A split UTF-8 character may appear as a replacement character. The engine uses bytes throughout. For structured records see the [five runnable recipes](../examples/streaming/recipes.py).

### When the output is empty

**No bytes sent yet** means the replay is still in progress. At the final step, the lab distinguishes an empty input, an entirely removed field and a blocked request. The explanation appears outside the output bytes. A visible `—` in the output is an actual three-byte character. Select **Show hex bytes** to see `e2 80 94`.

### When the final output contains broken text

Try `é` with the byte regex `\xC3`. The input bytes are `c3 a9`. Remove leaves `a9` and Replace writes `5b 49 44 5d a9`. Neither is valid UTF-8. The lab announces this after the final step. Turn on **Show hex bytes** to see what the Python example writes. The `�` in the text preview is a display fallback. To remove the whole character, match `\xC3\xA9`.

## Build and test

From the checkout with Rust, the wasm32-unknown-unknown target and Node 22+ installed, run `sh examples/stream-lab/build.sh`. Open `dist/stream-lab.html`. Checkout paths and `CARGO_HOME` paths can contain spaces. The builder resolves a relative Cargo cache path from the repository root. The builder remaps both before embedding the WebAssembly module. CI builds and tests the demo inside a directory named `byte lab`. CI rebuilds the same revision offline in a second directory on the same runner and compares the complete HTML byte for byte. The [lab workspace generator](../examples/stream-lab/workspace.mjs) gives Cargo stable relative crate paths under `dist/lab/workspace` and points both manifests at the original Rust sources. This check covers checkout relocation. Builds on different platforms or toolchains may still differ. Use the checksum that came with the verified artifact. The builder checks 32 chunk sizes and embeds the engine and license notices. The lab export is optional and excluded from ordinary SDK builds.

Run the [browser scenarios](../examples/stream-lab/check.mjs) with `node examples/stream-lab/check.mjs` from the root after installing the pinned test dependencies below. Set `LAB_PYTHON` to a Python executable with StreamRedact installed to also execute generated examples. The tests cover 320, 390 and 1280 pixel layouts, keyboard playback, synthetic UTF-8 input, invalid settings, clipboard fallback and both dispatch outcomes with networking disabled.

## Reproduce the release check

Run the following from the checkout with Chrome, Node 24, Rust with the WebAssembly target, and Python 3.12. The temporary Python environment stays under the ignored build directory.

```sh
npm ci --prefix examples/stream-lab --ignore-scripts
python3.12 -m venv dist/lab-python
dist/lab-python/bin/python -m pip install --only-binary=:all: streamredact==0.4.0
LAB_PYTHON="$PWD/dist/lab-python/bin/python" sh examples/stream-lab/verify.sh
```

The [byte lab workflow](../.github/workflows/byte-lab.yml) runs [the scenarios](../examples/stream-lab/check.mjs) offline in Chrome. It checks the initial view and invalid pattern state with axe-core at each width. Automated checks cover a subset of accessibility issues. Before releasing, also check focus order and announcements with a screen reader. Download the verified HTML and checksum from the workflow run and verify with `shasum -a 256 -c SHA256SUMS` in the extracted directory.

A manual **Run workflow** also tests that same local HTML in Firefox on Linux.
To repeat this check after building the lab, run these commands from the checkout.
Replace `firefox` with `webkit` in both commands to check WebKit.

```sh
node examples/stream-lab/node_modules/playwright-core/cli.js install firefox
LAB_PYTHON="$PWD/dist/lab-python/bin/python" node examples/stream-lab/engines.mjs firefox
```

The [cross-browser check](../examples/stream-lab/engines.mjs) rejects HTTP requests,
checks focus after jumps, tests reflow with double-sized text and runs axe at
each width. At 320 pixels it also executes the generated Python examples.
Use only a trusted local build. The small viewports simulate phone layouts.

## Compare the replay with Python

The [replay check](../examples/stream-lab/trace.test.mjs) runs as part of `verify.sh`. It compares the final bytes, block decision and first match offsets against the installed Python package at all six read sizes. An [independent reference](../examples/stream-lab/trace_oracle.py) uses Python byte regexes on a shared subset of the syntax. Cases include overlapping and adjacent matches, a 4,096-byte field, marker expansion, incomplete IDs and invalid UTF-8.

With `LAB_PYTHON` set, [the browser test](../examples/stream-lab/snippets.mjs) also runs the Python code generated by a trusted local build at 320 pixels. It checks 29 synthetic inputs in three modes and six read sizes, including control characters, Unicode separators and 4,096 single-byte matches. It compares the exact hex output and byte count. Eleven exact-text cases also check against independent Python byte searches and membership, including punctuation, a case-only near miss and a 256-byte emoji value. For **Block**, it checks the recording sink contains either the original request once or no requests.

In **Replace**, the test compares the sent and retained counts after every read. In **Remove**, a native CPU may settle bytes earlier or later than WebAssembly. The test checks each implementation against the clean prefix at its own settled position, accounting for one possible byte of left context. Compare the final bytes after `finish()` when integrating a different runtime.

To rerun just this comparison after building the lab, use the installed interpreter from the previous section.

```sh
LAB_PYTHON="$PWD/dist/lab-python/bin/python" \
STREAMREDACT_WASM="$PWD/dist/lab/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm" \
node examples/stream-lab/trace.test.mjs
```

## Verify a saved copy

For the [0.4.0 release](https://github.com/anencore94/streamredact/releases/tag/v0.4.0), download both `SHA256SUMS` and `stream-lab.html`. From a current checkout, run `node examples/stream-lab/verify-download.mjs SHA256SUMS stream-lab.html`. The checker selects the HTML entry and rejects duplicate entries. On the original 0.4.0 tag, use `grep '  stream-lab.html$' SHA256SUMS | shasum -a 256 -c -` in the download directory.

If you saved the demo as `stream-lab.html`, compare it with the checksum from the successful [Byte lab workflow](https://github.com/anencore94/streamredact/actions/workflows/byte-lab.yml) for the revision being deployed. Download and extract the `verified-byte-lab` artifact into `dist/reference-lab`. From the checkout, run the following with Node 24.

```sh
node examples/stream-lab/verify-download.mjs dist/reference-lab/SHA256SUMS stream-lab.html
```

The checker reads the file without executing the page. It prints the SHA-256 digest and exits 0 on a match. A different build, a truncated download or an invalid manifest returns 1. Missing arguments return 2. A mismatch can also mean the live page and workflow run are from different builds. Use the checksum from the run that supplied the HTML. A browser's “Save complete page” option can rewrite HTML, so use the curl command above for an exact copy.

## Check a deployment without saving the page

Take the SHA-256 of `index.html` from the successful **Byte lab** run summary for the deployed revision. From the repository root, replace the placeholder below and run the [deployment check](../examples/stream-lab/verify-live.sh). It needs Bash, Node, Git and curl.

```bash
git fetch origin gh-pages
bash examples/stream-lab/verify-live.sh PASTE_THE_INDEX_HTML_SHA256_HERE
```

The script checks the fetched branch first. If it matches, it streams the public response into the same verifier without saving or executing the HTML. Expect two verified lines and exit 0. A branch mismatch stops before contacting Pages. If only the live check fails, check connectivity and Pages deployment status before retrying. A failed transfer returns 1 even if curl delivered the expected bytes. Invalid arguments return 2.

For [build 50102315315](https://github.com/anencore94/streamredact/actions/runs/50102315315), both checks passed after Pages published the update. Run `node --test examples/stream-lab/download.test.mjs` to exercise matching, stale and interrupted downloads offline.

The [download tests](../examples/stream-lab/download.test.mjs) cover renamed files, piped input, truncated content and ambiguous manifests.

## Verify a copy after the artifact expires

The workflow stores the downloadable files for seven days. For newer builds,
the **Verified byte lab** section of the successful main workflow summary also
records the source revision and SHA-256 of the uncompressed `index.html`.
Use the run linked from the [deployment commit](https://github.com/anencore94/streamredact/commits/gh-pages/).
Keep its digest with your offline copy while the run is available.
The ZIP archive has a different checksum.

To check the saved file without the manifest, replace the quoted value below
with the 64 lowercase hexadecimal digits from that trusted run.

```sh
digest='PASTE_THE_INDEX_HTML_SHA256_HERE'
node examples/stream-lab/verify-download.mjs --sha256 "$digest" stream-lab.html
```

Use `-` for piped input. A digest obtained from the same untrusted download
cannot establish that the file came from the project.
