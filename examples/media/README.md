# Mask an image and mute a recording

Open [index.html](index.html) locally to compare and play the saved files. To make a single file with downloadable samples, run `python -I examples/media/offline.py demo.html` from the repository root. Both versions work without a network connection. These are synthetic inputs. The optional Python adapters below process actual PNG pixels and PCM samples locally using the published StreamRedact scanner.

| Original | Masked |
| --- | --- |
| ![Ticket and seven-digit reference](ticket.png) | ![Only the six-digit ticket is covered](masked.png) |
| [Hear all five digits](digits.wav) | [Hear the gap at 1.73–2.28 s](muted.wav) |

## Run from the repository root

Use a fresh Python 3.12 environment. The speech package may require a C compiler. The OCR adapter needs Tesseract's English model. The commands download dependencies and the model, then run locally.

```sh
python -m pip install streamredact==0.3.0 -r examples/media/requirements.txt
work=$(mktemp -d)
curl -fsSL https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/87416418657359cb625c412a48b6e1d6d41c29bd/eng.traineddata -o "$work/eng.traineddata"
MEDIA_TESSDATA="$work" sh scripts/check-media.sh python
python -I examples/media/redact.py examples/media/ticket.png "$work/masked.png" --tessdata "$work" --pattern 'DEMO-[0-9]{6}\b'
python -I examples/media/redact.py examples/media/digits.wav "$work/muted.wav" --digits --pattern '\bthree\b'
echo "$work"
```

Each command reports one matching word. Try `--pattern four` with a new output name. Repeat `--pattern` for more words. The script refuses to overwrite files and stops before writing if nothing matched. Only use a new output after a successful exit.

- **Image.** Use a single opaque RGB PNG up to 16 megapixels. Tesseract supplies English word rectangles. The adapter paints each matching box black with five pixels of padding and writes a new PNG without source metadata.
- **Audio.** Use a mono 16 kHz 16-bit PCM WAV up to 60 seconds. PocketSphinx supplies English word timestamps. The adapter zeros every sample in each selected interval with 100 ms padding on either side. The clip keeps its length. Use `--digits` only for isolated spoken digits. Omit it for general English recognition.
- **Limits.** Each word is scanned independently. A partial match hides the whole word. Rules spanning multiple words or split OCR tokens will miss. These batch examples do not change gateway acceptance or handle live media. Recognition can miss a second target even when one word matched. Padding can cover neighboring content. Keep inputs local and check every export before sharing. Use only trusted files and a private working directory.

The ticket is a generated test card. The five English digits were synthesized individually with eSpeak NG (US English, 145 words/minute) and separated by silence. The [tests](../../integration/optional/test_media.py) compare the exported pixels and PCM samples against those fixtures. Re-recognition can miss an unchanged word after a pause changes.
