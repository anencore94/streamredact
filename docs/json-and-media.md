# What should leave the application?

Need a modified file? [Run the offline PNG and WAV demo](../examples/media/README.md). The workflows below export only text.

## JSON carries the text

A caption service sends two JSON messages. Each contains a new piece of the same sentence.

```jsonl
{"final":true,"text":"Call: DEMO\u002d12"}
{"final":true,"text":"3456 closed"}
```

After JSON decoding, the viewer sees `Call: DEMO-123456 closed`. The escape represents a hyphen. Serializing either object again preserves its text. Even a regex on each decoded message misses the ID because neither message contains it in full.

| Approach | What the viewer sees | When to use it |
| --- | --- | --- |
| Serialize each object with JSON | `Call: DEMO-123456 closed` | Transport when no masking is required |
| Decode, join, replace with a regex, serialize | `Call: [ID] closed` | A small field that can wait until completion |
| Decode, filter across deltas, serialize the filtered output | `Call: [ID] closed` | Captions or logs that should start arriving before the field ends |

If a known JSON key always contains a secret, drop that key before serialization. For matches inside text, parse the framing first. Editing raw JSON bytes can miss escapes or damage the syntax. Use one filter per logical field. A push can return nothing while a match is undecided. Finish once at normal completion and let the serializer escape the replacement.

## Try both workflows

From a checkout in a Python 3.10+ virtual environment, run the [example](../examples/streaming/media_text.py). It starts with synthetic recognition results. No model, media file or API key is needed.

```sh
python -m pip install streamredact==0.4.0
python -I examples/streaming/media_text.py
```

```text
{"summary": "Screenshot: [ID] closed"}
Call: [ID] closed
```

### Screenshot to support ticket

Run optical character recognition (OCR) inside your trusted environment. Feed the ordered fragments of one text region to `ticket`, preserving actual spaces. Send only the new summary to the ticket system. The original screenshot still contains the ID. Keep it and the raw OCR response out of attachments and logs.

If the recipient needs the image, a separate image processor must map matches to bounding boxes, cover the pixels, flatten the result and check the exported file. A missed OCR character can defeat the rule. Withhold the image if coverage is uncertain.

### Speech to live captions

Run speech recognition inside the same trust boundary. Feed `captions` only one utterance at a time. It ignores revisable drafts and processes committed text increments. Append each returned JSON delta to the display. The example joins them only to print the final line. If the recognizer repeats the full transcript on each update, derive stable increments first or wait for the final transcript. Never forward a draft in parallel.

The audio still contains the spoken ID. To share a recording, separately align the words to timestamps, mute the relevant intervals and verify the export. Spoken digits may arrive as words and escape a numeric pattern. Sending media to a cloud recognizer already shares it with that service.

Neither workflow scans base64, pixels or audio samples. If a denial must mean zero provider bytes, [hold the complete request before dispatch](stream-redaction.md#block-before-async-dispatch). Refuse unsupported media. Previously emitted captions cannot be recalled.
