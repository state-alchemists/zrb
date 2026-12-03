🔖 [Documentation Home](../README.md) > [Configuration](./) > [LLM Configuration](llm-config.md) > Voice and Camera

# LLM Voice and Camera

Dictation, spoken replies, the camera, and screenshots.

## Table of Contents

- [Voice and Camera](#voice-and-camera)
  - [Voice preset](#voice-preset)
  - [Voice in the page](#voice-in-the-page)
  - [Dictation (speech-to-text)](#dictation-speech-to-text)
  - [Speech (text-to-speech)](#speech-text-to-speech)
  - [Emotion](#emotion)
  - [Camera](#camera)
  - [Screenshot](#screenshot)

---

## Voice and Camera

The optional features of `zrb llm chat`, each added with one call and read from these variables **when a session starts**, so `zrb_init.py` may change them after importing zrb. A setting passed to `CameraConfig`, `ScreenshotConfig`, `DictationConfig` or `SpeechConfig` in code wins over its variable; see [Voice and camera](../llm/voice-camera.md) for that, [Programming the Voice](../llm/programming-the-voice.md) for recipes and Python extension points, and [Voice & Photo Troubleshooting](../llm/voice-photo-troubleshooting.md) for platform setup. Audio dependencies (sounddevice, numpy, vosk) load only when the microphone first opens, costing nothing at startup.

### Voice preset

Most sessions need only one setting. `ZRB_LLM_VOICE` sets how a session talks with you by moving the defaults of the settings that decide it; any of them set on its own still wins. `zrb chat --voice conversation` makes the same choice for one run, and `zrb chat --volume 60` sets `ZRB_LLM_SPEECH_VOLUME` for one run; neither is written anywhere, so the next session starts from the environment again.

| `ZRB_LLM_VOICE` | Replies read aloud (`ZRB_LLM_SPEECH_ENABLED`) | Always listening (`ZRB_LLM_DICTATION_MODE`) | Talk over zrb (`ZRB_LLM_DICTATION_BARGE_IN_ENABLED`) | zrb's voice out of the microphone, macOS (`ZRB_LLM_DICTATION_ECHO_CANCEL_ENABLED`) |
|---|---|---|---|---|
| `off` (default) | `off` | `ptt` | `off` | `off` |
| `speak` | `on` | `ptt` | `off` | `off` |
| `turns` | `on` | `hands_free` | `off` | `off` |
| `conversation` | `on` | `hands_free` | `on` | `on` |

```bash
export ZRB_LLM_VOICE=conversation   # talk with zrb, and interrupt it
```

### Voice in the page

One setting moves the whole voice off this machine. `ZRB_LLM_FACE_SERVER_URL` names the face server whose page carries a microphone and a speaker, and both halves follow it at once: dictation reads the microphone from that server's `GET /audio/in`, and every sentence speech says is posted to its `POST /say`. This machine then opens no microphone and no output stream, which is what makes the voice belong to where the page is — a phone held across the room — instead of to the laptop it happens to run on.

It decides over `ZRB_LLM_SPEECH_PLAYER` and over the fallbacks: no sentence is handed to a player program here, and a backend that made no audio zrb could post leaves the sentence unsaid, since either would say it a second time in a second room. A server that cannot be reached is reported, not stood in for. Echo cancellation is the browser's — the page asks `getUserMedia` for it — so `ZRB_LLM_DICTATION_ECHO_CANCEL_ENABLED` is not used while this is set, and `ZRB_LLM_DICTATION_DEVICE` names nothing.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_FACE_SERVER_URL` | Base URL of the face server whose page carries the microphone and the speaker, such as `http://127.0.0.1:7777`. The microphone route carries raw 16-bit mono PCM at 16 kHz, and the speaker route takes the PCM the speech backend made, at the rate it names in `X-Sample-Rate`; nothing here resamples. It is also the page a photo comes from, when the camera names a device only that page has ([Camera](#camera)). Empty keeps both devices on this machine, exactly as they were, and offers no page's camera. A transport registered with `use_page_transport` is used instead of this, whatever it says | (empty) |
| `ZRB_LLM_FACE_SERVER_TOKEN` | Token sent as `Authorization: Bearer <token>`, which the server's routes want once its own `ZRB_AVATAR_TOKEN` is set. Unset here, `ZRB_AVATAR_TOKEN` is read instead, so one token names both sides of the pair | (empty) |

```bash
export ZRB_LLM_FACE_SERVER_URL=http://127.0.0.1:7777   # the page has the microphone and the speaker
```

Until 4.1.0 these two were called `ZRB_LLM_VOICE_REMOTE_URL` and `ZRB_LLM_VOICE_REMOTE_TOKEN`. The setting was named for the voice because the voice was all it moved, though the same page also holds a camera and a text box; it names the server now. The old names are still read, and stop being read at the next major.

A page whose routes or payload are not this server's is not a setting at all: a transport registered with `use_page_transport` supplies the microphone, the speaker and the text box, wins over `ZRB_LLM_FACE_SERVER_URL`, and is refused if it says `is_local` while that URL is set ([Voice and Camera → Your own backend](../llm/voice-camera.md#your-own-backend)).

### Dictation (speech-to-text)

`/voice` starts recording; a pause or `/voice` again stops it, and the transcript is submitted like a typed message. `/handsfree` switches to always listening: each utterance is submitted as a turn, or answers the tool approval or question being asked. With speech on too (`/speech`), that is a voice conversation (see [Voice and camera § Talking with zrb](../llm/voice-camera.md#talking-with-zrb)).

Every duration below is in **seconds** (a `float`), unlike the millisecond knobs elsewhere in the configuration docs.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_DICTATION_MODE` | Mode a session starts in: `ptt` or `hands_free` | `ptt`, or as `ZRB_LLM_VOICE` sets it |
| `ZRB_LLM_DICTATION_COMMANDS` | Aliases that start and stop a push-to-talk recording | `/voice, /v` |
| `ZRB_LLM_DICTATION_HANDS_FREE_COMMANDS` | Aliases that switch hands-free on and off | `/handsfree` |
| `ZRB_LLM_DICTATION_BACKEND` | Speech-to-text service: `vosk` (offline, and the only one that transcribes while you speak), `whisper` / `moonshine` / `funasr` (local, on Pipecat), `sensevoice` (local, on sherpa-onnx), `openai`, `google`, or `multimodal` (uses `ZRB_LLM_MULTIMODAL_MODEL`) | `vosk` |
| `ZRB_LLM_DICTATION_STT_MODEL` | Which model of the named local service to run, e.g. `small` for `whisper` or `medium-streaming` for `moonshine`; empty uses the service's own default. Ignored by `vosk`, `openai`, `google` and `multimodal` | (empty) |
| `ZRB_LLM_DICTATION_WAKE_WORDS` | Comma-separated; in hands-free mode only utterances starting with one count. Said alone, one accepts the next utterance within `ZRB_LLM_DICTATION_WAKE_WINDOW` seconds | (none) |
| `ZRB_LLM_DICTATION_WAKE_WINDOW` | Seconds a lone wake word keeps listening | `8.0` |
| `ZRB_LLM_DICTATION_THRESHOLD` | RMS microphone level that counts as speech (`zrb voice mic-test` in `examples/voice-interaction` measures yours) | `0.01` |
| `ZRB_LLM_DICTATION_NOISE_MARGIN` | How many times louder than the room's own background speech must be to be heard at all, so a conversation going on around the microphone does not open a turn. It follows the room: it changes nothing in a quiet one, and lifts the bar over the noise in a loud one. Your own speech heard while zrb is silent measures as the room too, so a long sentence with no breath in it can hold the bar over your next words until one is heard. `0` counts the room not at all | `2.0` |
| `ZRB_LLM_DICTATION_SILENCE` | Seconds of silence that end an utterance; at least one block (`ZRB_LLM_DICTATION_BLOCK_DURATION`) | `1.0` |
| `ZRB_LLM_DICTATION_MIN_SILENCE` | With a backend that transcribes while you speak (`vosk`), seconds of silence that end an utterance once it has words; `0` always waits `ZRB_LLM_DICTATION_SILENCE` | `0.5` |
| `ZRB_LLM_DICTATION_MIN_SPEECH` | Shortest speech kept, in seconds; shorter is a cough or a click | `0.25` |
| `ZRB_LLM_DICTATION_MIN_WORDS` | Fewest words a hands-free utterance needs to reach the model when it is not interrupting zrb (`ZRB_LLM_DICTATION_BARGE_IN_MIN_WORDS` applies there); raise it in a public place, where a stranger's single word would otherwise open a turn. A stop word, a yes/no, or an answer to the prompt being asked always counts | `1` |
| `ZRB_LLM_DICTATION_MAX_UTTERANCE` | Longest utterance, in seconds; `0` means no limit | `30.0` |
| `ZRB_LLM_DICTATION_MAX_BACKLOG` | Seconds of hands-free audio kept while an utterance is being transcribed, so what you say meanwhile is not lost; older audio is dropped. `0` means no limit | `30.0` |
| `ZRB_LLM_VOICE_MOVES_SHELL_ENABLED` | Whether a dictated message moves a running `Shell` command to the background, the way `Ctrl+G` does, so the words are read in the same turn instead of after the command. It never interrupts the turn either way — this only decides whether a command steps aside. Leave it `off` where the microphone may catch words you did not mean | `off` |
| `ZRB_LLM_DICTATION_PRE_ROLL` | Seconds kept from before speech is detected, so the first word is not clipped; `0` keeps none | `0.3` |
| `ZRB_LLM_DICTATION_BARGE_IN_ENABLED` | `on` lets hands-free hear you while zrb speaks, on speakers too: zrb's voice is held at once, stops if what you said is words meant for it, and carries on if not. Speech over zrb must be `ZRB_LLM_DICTATION_BARGE_IN_MARGIN` times louder than zrb's voice reaches the microphone and at least `ZRB_LLM_DICTATION_BARGE_IN_MIN_WORDS` words. `off`: the microphone stays deaf while zrb speaks, and you take turns | `off`, or as `ZRB_LLM_VOICE` sets it |
| `ZRB_LLM_DICTATION_BARGE_IN_HOLD` | With barge-in on, whether speech heard over zrb holds its voice at once, before anything about it is known. `on`: zrb is paused as soon as the microphone hears loud speech over it, and the words then stop it or give the pause back — on speakers, zrb's own voice crossing the bar is heard as a brief stutter. `off`: nothing is held on loudness; a stop word or a wake word seen in the live transcript of a backend that transcribes while you speak (`vosk`) stops zrb as soon as it is heard, and anything else stops it once the utterance is transcribed, so a room loud enough to keep crossing the bar cannot make zrb stutter. Barge-in itself is unchanged either way | `on` |
| `ZRB_LLM_DICTATION_BARGE_IN_MARGIN` | With barge-in on, how many times louder than zrb's own voice, as the microphone hears it (the median over its last few seconds), speech over zrb must be (3 is about 10 dB). It follows the volume and the room; on headphones zrb is not heard and `ZRB_LLM_DICTATION_THRESHOLD` applies | `3.0` |
| `ZRB_LLM_DICTATION_BARGE_IN_MIN_WORDS` | With barge-in on, the fewest words said over zrb, or while a turn runs, that reach it; fewer are taken for zrb's own voice or noise, and zrb carries on. A stop word, or an answer to the prompt being asked, always counts | `2` |
| `ZRB_LLM_DICTATION_BARGE_IN_MIN_SPEECH` | Seconds of speech over zrb's voice that pause it, so a click does not; it then stops only if what was said has words. Shorter words over zrb (a crisp "stop") do not pause it, but still stop it once transcribed | `0.3` |
| `ZRB_LLM_DICTATION_INTERRUPT_JUDGE_ENABLED` | With barge-in on, whether the small model is asked what an interrupting utterance asks of zrb, so "please fucking stop", the same stop said twice, or a stop in another language cancels the turn instead of reaching the model. The word lists answer first, for free, and stand when the model is slow, unconfigured or unsure. `off`: the word lists decide alone | `on` |
| `ZRB_LLM_DICTATION_INTERRUPT_JUDGE_MAX_WORDS` | Most words said over zrb that the judge is asked about, once the word lists could not read them. Longer is a request and steers the turn without waiting on a model; a stop in other words is short | `5` |
| `ZRB_LLM_DICTATION_INTERRUPT_JUDGE_TIMEOUT` | Seconds the judge has to read what was said over zrb. A later verdict is dropped and the word lists decide, which only quiets zrb's voice and lets the turn go on, so raise it for a slow model or link | `2.0` |
| `ZRB_LLM_DICTATION_INTERRUPT_JUDGE_MODEL` | Model that decides that. Empty uses the small model (`ZRB_LLM_SMALL_MODEL`, else the main model). A cloud model costs a round trip on the words that stop zrb, so a fast local one answers sooner | |
| `ZRB_LLM_DICTATION_APPROVE_WORDS` | Phrases that approve a tool approval when a hands-free answer is made only of them and polite words ("yes please"). Any other answer denies it, with what was said as the reason | `yes, yeah, yep, ok, okay, sure, approve, accept, go ahead, do it` |
| `ZRB_LLM_DICTATION_DENY_WORDS` | Phrases that deny a tool approval when a hands-free answer is made only of them and polite words ("no thanks") | `no, nope, deny, cancel, stop, don't` |
| `ZRB_LLM_DICTATION_STOP_WORDS` | Phrases that, said alone over zrb or while a turn runs with barge-in on, stop zrb speaking and cancel the turn instead of reaching the model. Said first and followed by more words ("hold on, use postgres"), one cancels the turn and the words are sent as a new message. A list of their own, so "no" can deny an approval without stopping anything | `stop, wait, hold on, cancel, halt, abort, stop it, stop talking, shut up, quiet, wait a moment, wait a second, hold on a second, one moment, never mind, forget it` |
| `ZRB_LLM_DICTATION_HUSH_WORDS` | Phrases that, said alone over zrb or while a turn runs with barge-in on, only quiet zrb's voice: the turn goes on and the words are sent nowhere. A stop word outranks one in both lists | `okay, ok, alright, got it, i got it, understood, i see, enough, that's enough` |
| `ZRB_LLM_DICTATION_POLITE_WORDS` | Words a yes or a no may carry without changing it ("yes please", "no thanks"). Also set aside, with fillers ("uh", "hey") and a sentence said twice, before a stop or hush word is matched, so "stop please" and "wait wait" are stops | `please, thanks, thank, you` |
| `ZRB_LLM_DICTATION_BLOCK_DURATION` | Seconds of audio per microphone block: the step every other listening duration is counted in, and how often speech is checked | `0.1` |
| `ZRB_LLM_DICTATION_ECHO_CANCEL_ENABLED` | `on`: on macOS, the microphone opens through the system's voice processing (what calls use), which takes zrb's own voice out of it, so what you say over zrb is transcribed without zrb's words. It also evens out your level and quiets the room. Default microphone only: with `ZRB_LLM_DICTATION_DEVICE` set, or without `pyobjc-framework-AVFoundation` (part of `zrb[voice]`), the microphone opens as usual and zrb logs why. On Linux, load PulseAudio's or PipeWire's echo-cancel module instead ([Hearing zrb in what you say](../llm/voice-camera.md#hearing-zrb-in-what-you-say)) | `off`; `on` under `ZRB_LLM_VOICE=conversation` |
| `ZRB_LLM_DICTATION_DEVICE` | Microphone PortAudio opens: a name, or the number `query_devices()` lists it under; `pulse` and `default` on a Linux or WSL machine are not the same microphone. Empty uses PortAudio's own default (`python -c "import sounddevice; sounddevice.query_devices()"` lists them) | (empty) |

Each backend uses only its own variables:

| Backend | Variable | Description | Default |
|---------|----------|-------------|---------|
| `openai` | `ZRB_LLM_DICTATION_OPENAI_MODEL` | Transcription model, e.g. `gpt-4o-transcribe` | `whisper-1` |
| `openai` | `ZRB_LLM_DICTATION_OPENAI_BASE_URL` | An OpenAI-compatible transcription server; empty is OpenAI's | (none) |
| `openai` | `ZRB_LLM_DICTATION_LANGUAGE` | Optional ISO-639-1 language hint, such as `en` or `id`; empty lets OpenAI detect the language | (empty) |
| `google` | `ZRB_LLM_DICTATION_GOOGLE_MODEL` | Gemini model | `gemini-2.5-flash` |
| `google`, `multimodal` | `ZRB_LLM_DICTATION_TRANSCRIBE_PROMPT` | Instruction sent with the audio; the default preserves the spoken language and does not translate | `Transcribe exactly what is spoken. Do not translate or paraphrase. Return only the transcription.` |
| all | `ZRB_LLM_DICTATION_DETECT_EMOTION_ENABLED` | `on` has emotion2vec+ hear the tone of each hands-free utterance while it is transcribed, with any backend, streaming ones included. A confident happy, sad, angry or surprised rides on the turn, not in your words: the model reads `Input: user via microphone/dictation, sounding sad (0.82)` in its live context, and [emotion](#emotion) fires the `Emotion` hook with it. Needs `pip install funasr torch`; without them dictation goes on without the tone and says why. Push-to-talk text is submitted as typed text, so it carries none | `off` |
| all | `ZRB_LLM_DICTATION_EMOTION_MODEL` | Hugging Face repo of the emotion2vec+ model, downloaded on first use. On RAVDESS (actors, 180 clips) `emotion2vec_plus_base` was right 97% of the time at ~0.3 s a clip on a CPU; `emotion2vec_plus_large` is larger | `emotion2vec/emotion2vec_plus_base` |
| all | `ZRB_LLM_DICTATION_EMOTION_MIN_SCORE` | Lowest score (0–1) a tone needs to be reported | `0.5` |
| all | `ZRB_LLM_DICTATION_EMOTION_OUT_OF_PROCESS_ENABLED` | `on` loads emotion2vec+ in a child process instead of the chat's own. funasr copies the 1.1 GB checkpoint into the model, so the load peaks ~2 GB above what the model keeps; beside the transcriber and the speech model that peak is often what the kernel's OOM killer picks. In a child the spike is the child's, and the child asks to be killed first: a machine that runs out loses the tone, not the conversation. The tone is heard from the second utterance on, and the chat costs one process while it is loaded | `off` |
| `sensevoice` | `ZRB_LLM_DICTATION_SENSEVOICE_MODEL` | Hugging Face repo `model.int8.onnx` and `tokens.txt` are downloaded from on first use. Needs `pip install sherpa-onnx huggingface_hub`. `ZRB_LLM_DICTATION_LANGUAGE` is `auto` or one of `zh`, `en`, `ja`, `ko`, `yue` | `csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17` |
| `sensevoice` | `ZRB_LLM_DICTATION_SENSEVOICE_THREADS` | CPU threads it decodes with | `4` |
| `vosk` | `ZRB_LLM_DICTATION_VOSK_MODEL_NAME` | Model directory name (without `.zip`), downloaded from `<VOSK_MODEL_URL>/<name>.zip` | `vosk-model-small-en-us-0.15` |
| `vosk` | `ZRB_LLM_DICTATION_VOSK_MODEL_URL` | Base URL for the model zip (extracted to `~/.cache/vosk/`) | `https://alphacephei.com/vosk/models` |
| `vosk` | `ZRB_LLM_DICTATION_VOSK_DOWNLOAD_TIMEOUT` | Seconds to wait for the model server to answer; `0` means the transfer is not capped, though a stalled connection still gives up after 30 s | `120` |
| `vosk` | `ZRB_LLM_DICTATION_VOSK_MAX_DOWNLOAD_MB` | Megabytes of model zip accepted; `0` means no limit | `4096` |
| `vosk` | `ZRB_LLM_DICTATION_VOSK_MAX_UNCOMPRESSED_MB` | Megabytes the model may take once extracted, every file summed (bounds a decompression bomb); `0` means no limit | `8192` |
| `vosk` | `ZRB_LLM_DICTATION_VOSK_MAX_FILE_MB` | Megabytes for any one file in the archive; `0` means no limit | `4096` |
| `vosk` | `ZRB_LLM_DICTATION_VOSK_MAX_FILES` | Files the archive may hold; `0` means no limit | `10000` |
| `vosk` | `ZRB_LLM_DICTATION_VOSK_CONFIDENCE` | Lowest average word confidence (0–1) a hands-free transcript may have and still reach the model; vosk scores the words it makes out of noise low. Push-to-talk keeps every word. `0` uses no floor | `0` |

The `multimodal` backend's system prompt is the `multimodal_audio` prompt file, overridable like any prompt through `ZRB_LLM_PROMPT_DIR`.

### Speech (text-to-speech)

Reads the reply a sentence at a time as it streams, tool approvals, questions, and a tool call that starts after a silence aloud. `/speech` switches it off and on during a session, dropping anything not yet said.

The same reply is on screen while it is being read, so it can be answered before the voice has finished it. Sending a message — typed, dictated, or from another channel — hushes the voice: the sentence in flight is cut and anything queued is dropped, while the turn itself goes on. It is the hush a spoken barge-in does, reached from the keyboard, and it means speech is never allowed to describe a turn you have already moved past. Answering a prompt hushes it too, without your sending anything: a question is spoken before its dialog appears, and whether you pick an option with the arrow keys or type an answer, the question being read stops there. Nothing else shortens a reply: a long one is read in full.

What is read aloud is what the reply marks: a `<spoken>…</spoken>` block is heard word for word, and everything outside it — code, tables, file paths, the long explanation — is on screen only. The block holds the answer in about three sentences, and the emoji it opens with is the reply's emotion; neither marker ever reaches the screen or the voice. On screen the block is set off as a blockquote, so the part being read aloud can be found at a glance and never has to be guessed from the shape of the prose. A quote the reply writes for itself is typography rather than a block: it is set off on screen and never read aloud, block or no block, so quoting the documentation is not asking to have it heard. A reply with no block is read in full, minus the paragraphs it quoted, so a model that forgets one is never silent. Before that happens, the small model is asked for the line the listener should have heard, and that line is spoken in its place: one call at the end of the turn, with the reply as its only input, so the reply on screen is untouched and a slow or missing model costs a pause rather than the whole reply. `ZRB_LLM_SPEECH_REPAIR_ENABLED=off` reads the reply whole instead. When a reply needed a block and opened none, the next turn says so in one line: by then the reply has already been spoken, so the prompt is the only place the writer can learn it. `ZRB_LLM_SPEECH_BLOCK_NOTICE_ENABLED=off` stops that line; a short answer, a reply while speech is off, and a sub-agent's words are never noticed at all. A tag written inside backticks or a fenced block is the tag being quoted, not used, and opens nothing — which is how a reply about the syntax can name it without swallowing itself.

`ZRB_LLM_SPEECH_STRUCTURED_REPLY=on` asks the task speech was enabled on for two fields instead — `spoken`, the line for the ear, and `body`, everything for the screen — and the harness writes the block around `spoken`. The marker is then never the model's to forget: an unclosed block cannot happen, and the detail cannot be read aloud by a missed close. The price is timing: the exchange is a structured answer, so the reply is spoken when it is complete rather than sentence by sentence while it is written, and `ZRB_LLM_SPEECH_STREAM` no longer changes when the voice starts. The repair and the missing-block notice are for the tag mode; in structured mode the `spoken` field is the whole instruction and an empty one means silence. This is the experimental path for the failure above, not the default.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_SPEECH_ENABLED` | Speak from the start of a session; `/speech` switches it either way | `off`, or as `ZRB_LLM_VOICE` sets it |
| `ZRB_LLM_SPEECH_COMMANDS` | Aliases that switch speech off and on | `/speech` |
| `ZRB_LLM_SPEECH_EVENTS` | What to speak: `reply`, `approval`, `question`, `progress` (a tool call starting after a silence: "Running a command.") | `reply, approval, question, progress` |
| `ZRB_LLM_SPEECH_BACKEND` | `auto` (`termux` on Termux, `say` on macOS, else `espeak-ng`), `termux`, `say`, `espeak-ng`, `openai`, `gemini`, or `kokoro` / `piper` / `pocket` (local, on Pipecat, with zrb playing the audio). A failing backend falls back to the local engine | `auto` |
| `ZRB_LLM_SPEECH_VOICE` | Voice name for the backend (for `termux`, the `-v` variant); empty uses its default (system voice, `en-us+m3`, `alloy`, `Sulafat`, `af_heart` for `kokoro`, `en_US-ryan-high` for `piper`, `alba` for `pocket`) | (none) |
| `ZRB_LLM_SPEECH_EMOTION_VOICES` | JSON object of the voice a reply is read in by the emotion it opens with, under [emotion](#emotion): `happy`, `sad`, `angry`, `surprised`, `relaxed`, `neutral`. A missing emotion, and every line that is not a reply, uses `ZRB_LLM_SPEECH_VOICE`. Honored by the Pipecat services (`pocket`, `kokoro`, `piper`); with `pocket` each voice is a `.wav` to clone, and the clip's tone carries over | `{}` |
| `ZRB_LLM_SPEECH_STYLE` | How `openai` and `gemini` should sound, in plain words (tone, pace, warmth); a direction, not read aloud. Empty uses the voice's default manner. The local engines ignore it | a warm, clear, conversational colleague |
| `ZRB_LLM_SPEECH_RATE` | Words per minute for `say` and `espeak-ng` | `165` |
| `ZRB_LLM_SPEECH_VOLUME` | Output volume as a percentage of the speech's own level, held to 0–200; `/volume 15` sets it to fifteen percent, `/volume +++` raises it three steps and `/volume --` lowers two. Applied where zrb plays the audio itself — a player program, or a backend that hands its WAV to one, keeps its own; `--volume 60` sets it for one run | `100` |
| `ZRB_LLM_SPEECH_STREAM` | Speak a reply a sentence at a time while it is written, and the text before a tool call when the call starts. `off` reads the whole reply once the turn ends. Either way it is read whole, however long it is | `on` |
| `ZRB_LLM_SPEECH_STRUCTURED_REPLY` | Ask the agent for a structured reply — a `spoken` line and a `body` — instead of a `<spoken>` block the model must close. The harness writes the block from the fields, so a missing marker cannot read the detail aloud; the reply is spoken when complete, not sentence by sentence. Turn it on with speech | `off` |
| `ZRB_LLM_SPEECH_CHUNK_MAX_CHARS` | Longest run of prose, in characters, said as one piece while a reply streams; prose past it is cut at a clause break, else a space. A local engine drops words past its own token window, so a voice that reads too little at once wants this lower — `180` characters stays inside the 50 tokens Pocket TTS takes | `250` |
| `ZRB_LLM_SPEECH_BLOCK_NOTICE_ENABLED` | Tell the model, on the turn after one, that its last reply opened no `<spoken>` block. The notice is one line in the next request, and the only place the writer learns it: the reply has already been spoken by then, so no tool result carries the news. It never fires for a short answer, for a reply while speech is off, or for a sub-agent's words | `on` |
| `ZRB_LLM_SPEECH_REPAIR_ENABLED` | Write the line the listener should have heard, for a reply that needed a `<spoken>` block and opened none, instead of reading that reply whole — a reply built around a table was otherwise heard as a table. The small model is asked once, at the end of the turn, with the reply as its only input — **as written, tables and code included**, since a table is what the line has to summarise — and `ZRB_LLM_SPEECH_REPAIR_TIMEOUT` bounds the wait. The reply on screen is untouched; a failed or late repair reads the reply whole | `on` |
| `ZRB_LLM_SPEECH_REPAIR_MODEL` | Model that writes the repaired line. Empty uses the small model (`ZRB_LLM_SMALL_MODEL`, else the main model), so the reply goes to the provider the conversation already uses; naming another provider sends it there | empty |
| `ZRB_LLM_SPEECH_REPAIR_TIMEOUT` | Seconds the repair may take before the reply is read whole; `0` means no limit. The wait is bounded outside the model call, so a resolver that blocks still falls back on time | `15` |
| `ZRB_LLM_SPEECH_PROGRESS_INTERVAL` | With `progress` in `ZRB_LLM_SPEECH_EVENTS`, seconds of silence after which a tool call starting is announced; `0` announces nothing | `8` |
| `ZRB_LLM_SPEECH_OPENAI_MODEL` | Model for `openai` | `gpt-4o-mini-tts` |
| `ZRB_LLM_SPEECH_OPENAI_BASE_URL` | API base URL for `openai` | `https://api.openai.com/v1` |
| `ZRB_LLM_SPEECH_GEMINI_MODEL` | Model for `gemini` | `gemini-2.5-flash-preview-tts` |
| `ZRB_LLM_SPEECH_TIMEOUT` | Seconds a cloud backend may take; `0` means no limit | `15` |
| `ZRB_LLM_SPEECH_TERMUX_LANGUAGE` | Language for `termux` (`-l`), e.g. `en`; empty is the phone's | (none) |
| `ZRB_LLM_SPEECH_TERMUX_ENGINE` | Android TTS engine for `termux` (`-e`) | (none) |
| `ZRB_LLM_SPEECH_TERMUX_REGION` | Region for `termux` (`-n`), e.g. `US` | (none) |
| `ZRB_LLM_SPEECH_TERMUX_RATE` | Speech rate for `termux`; `1.0` is normal | `1.0` |
| `ZRB_LLM_SPEECH_TERMUX_PITCH` | Pitch for `termux`; `1.0` is normal | `1.0` |
| `ZRB_LLM_SPEECH_TERMUX_STREAM` | Android audio stream for `termux` (`-s`): `ALARM`, `MUSIC`, `NOTIFICATION`, `RING`, `SYSTEM`, `VOICE_CALL` | (none) |
| `ZRB_LLM_SPEECH_PLAYER` | `auto`: zrb plays speech itself through sounddevice when the `zrb[voice]` extra is installed and the backend can render audio (`say`, `espeak-ng`, `openai`, `gemini`), so speech can pause while you talk over it; else a player program. A cloud backend with `ZRB_LLM_SPEECH_WAV_PLAYER` set uses that player, and a device that cannot open sends the rest of the session to a player program. `command`: always a player program. Any other value is logged and read as `auto` | `auto` |
| `ZRB_LLM_SPEECH_WAV_PLAYER` | Command playing the cloud backends' WAV, the path appended (e.g. `mpv --really-quiet`); set, it plays every sentence even under `ZRB_LLM_SPEECH_PLAYER=auto` (and speech can then not pause); empty picks `afplay`, `paplay`, `aplay` or `ffplay` | (none) |
| `ZRB_LLM_SPEECH_LOCK_FILE` | File locked while speech plays, so one user's sessions take turns and dictation ignores zrb's own voice. The lock is per user: the default is in the user's own directory (created owner-only), not the shared temp dir | `~/.<root group name>/llm-speech/speech.lock` |
| `ZRB_LLM_SPEECH_LOCK_TIMEOUT` | Seconds a sentence being spoken right now (`Speaker.speak`) may wait for another session to finish before giving up; a queued sentence — a reply or a narration line — waits its turn instead, however long that takes, and a new message or an interrupt drops it at once | `30` |
| `ZRB_LLM_SPEECH_DRAIN_TIMEOUT` | Seconds queued speech may still play after zrb exits | `30` |
| `ZRB_LLM_SPEECH_PLAYER_TIMEOUT` | Seconds one utterance may play; `0` means no limit | `120` |
| `ZRB_LLM_SPEECH_PLAYER_BLOCK_FRAMES` | Samples per block when zrb plays speech itself; smaller pauses and stops sooner, larger is kinder to a slow machine | `2048` |
| `ZRB_LLM_SPEECH_PLAYER_PREBUFFER_SECONDS` | Seconds of speech to have standing by before zrb starts playing a sentence, so a slow render is absorbed instead of heard; larger survives a slower machine and delays each sentence's first word by as much, `0` starts on whatever has arrived | `0.5` |
| `ZRB_LLM_SPEECH_PLAYER_READ_AHEAD` | Chunks of downloaded or rendered speech read ahead of playback | `64` |
| `ZRB_LLM_SPEECH_RENDER_TIMEOUT` | Seconds `say` or `espeak-ng` may take to render a sentence for zrb to play; `0` means no limit | `60` |
| `ZRB_LLM_SPEECH_STALL_TIMEOUT` | With `ZRB_LLM_SPEECH_TIMEOUT` at `0`, seconds `openai` audio may stop arriving before it is given up on | `30` |
| `ZRB_LLM_SPEECH_QUESTION_MESSAGE` | Said when the model asks a question with no text of its own | `A question is waiting for your answer.` |
| `ZRB_LLM_SPEECH_APPROVAL_MESSAGE` | Said when a tool call waits for approval: `{action}` is what the tool does, `{target}` a space and what the call is for (its own `purpose` argument when it gives one, otherwise the file or command), or empty | `I need to {action}{target}. I need your approval.` |
| `ZRB_LLM_SPEECH_APPROVAL_TARGET_KEYS` | Tool arguments tried, in order, for `{target}`, for a call carrying no `purpose` | `path, file_path, command, notebook_path` |
| `ZRB_LLM_SPEECH_APPROVAL_TARGET_MAX_CHARS` | Longest `{target}` read out; `0` leaves it out | `80` |
| `ZRB_LLM_SPEECH_PROGRESS_PHRASES` | JSON object of what progress narration says when a tool call starts: tool-name patterns (`*` and `?` wildcards, tried in order, the first match wins; `""` matches a call with no tool name) to a line, `{tool}` being the tool's name and any other name that argument of the call when it holds text of at most 80 characters (`"Editing {path}."`). A phrase naming an argument the call does not carry is skipped, so the catch-all `"*"` belongs last. A tool no pattern matches is not announced | English lines for the built-in tools, then `"LspRenameSymbol": "Renaming a symbol."`, `"Lsp*": "Checking the code."`, `"": "Working on it."`, `"*": "Using the {tool} tool."` |
| `ZRB_LLM_SPEECH_APPROVAL_ACTIONS` | JSON object of the `{action}` in `ZRB_LLM_SPEECH_APPROVAL_MESSAGE`: tool-name patterns, as above, to what the tool does. A tool no pattern matches is named as it is | English actions for the built-in tools that ask, then `"": "run a tool"`, `"*": "use the {tool} tool"` |
| `ZRB_LLM_SPEECH_PROGRESS_SILENT_TOOLS` | Tools never announced by progress narration | `TodoRead, TodoWrite, ActivateSkill, SearchSkill` |
| `ZRB_LLM_SPEECH_GEMINI_PROMPT` | What `gemini` is sent with no style: `{text}` is what to read. Without an instruction, Gemini may answer a short line instead of reading it | `Say: {text}` |
| `ZRB_LLM_SPEECH_GEMINI_STYLE_PROMPT` | What `gemini` is sent with `ZRB_LLM_SPEECH_STYLE` set: `{style}` and `{text}` | `{style}`, a blank line, `Say exactly this, and nothing else: {text}` |

A placeholder is replaced only where written; any other brace stays as it is. The prompts behind speech are prompt files, overridable like any prompt through `ZRB_LLM_PROMPT_DIR`: `speech_live` (while speech is on, asks the model to open every reply with a `<spoken>` block, a one-sentence answer included, holding the answer and the reason it is the answer in one breath — for a reply that explains, the conclusion, with the working below it — with everything the user will copy or compare outside it).

The cloud backends read `OPENAI_API_KEY`, and `GEMINI_API_KEY` or `GOOGLE_API_KEY`.

### Emotion

The model opens each reply with an emoji for how it feels, which zrb takes out before the reply is shown or kept (it reaches speech and hooks as `current_reply_emotion` instead), and the emotion of each reply, and the tone dictation heard each prompt in (`ZRB_LLM_DICTATION_DETECT_EMOTION_ENABLED`), fires the `Emotion` hook (see [hooks](../llm/hooks.md#emotion)). Emotions are VRM 1.0's preset expression names: `happy`, `sad`, `angry`, `surprised`, `relaxed`, `neutral`.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_EMOTION_ENABLED` | `on` asks the model for the emoji and fires the `Emotion` hook | `off` |

To hear it too, give each emotion its own voice with `ZRB_LLM_SPEECH_EMOTION_VOICES`. With `pocket`, a voice is a clip to clone, and a clip spoken in that emotion makes the reply sound that way:

```bash
ZRB_LLM_SPEECH_BACKEND=pocket
ZRB_LLM_SPEECH_VOICE=$HOME/voices/neutral.wav
ZRB_LLM_SPEECH_EMOTION_VOICES='{"happy": "'$HOME'/voices/happy.wav", "sad": "'$HOME'/voices/sad.wav"}'
```

A `.wav` costs Pocket about a second and a half each time the voice changes, since it derives the voice from the clip again. Export each clip once to a `.safetensors` voice state and name those instead, and a change is instant:

```python
from pocket_tts import TTSModel
from pocket_tts.models.tts_model import export_model_state

model = TTSModel.load_model()
export_model_state(model.get_state_for_audio_prompt("happy.wav"), "happy.safetensors")
```

The request to the model is the `emotion_live` prompt file, overridable like any prompt through `ZRB_LLM_PROMPT_DIR`.

### Camera

`/photo [device]` attaches a camera photo to the next message.

The same face server is where a camera that is not on this machine lives. With `ZRB_LLM_FACE_SERVER_URL` set, `auto` offers the page's cameras beside this machine's — the page announces them, each under its own name (`phone-back`, `phone-front`) — and a device this machine does not have is asked of the page. A name neither answers leaves no photo rather than another camera's, which is the rule `/photo` already kept for a device that failed. `remote` is that page on its own, for a session whose photos always come from the phone.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_CAMERA_COMMANDS` | Aliases for the camera command | `/photo, /p` |
| `ZRB_LLM_CAMERA_BACKEND` | `auto` (Termux:API on Android when installed, else ffmpeg — and the page's cameras once `ZRB_LLM_FACE_SERVER_URL` is set), `termux`, `ffmpeg`, or `remote` (that page only, which needs the URL) | `auto` |
| `ZRB_LLM_CAMERA_DEVICE` | Device used when the command names none; empty picks the platform default. On WSL, a `/dev/video*` path captures through Linux ffmpeg instead of Windows' `ffmpeg.exe` | (none) |
| `ZRB_LLM_CAMERA_TIMEOUT` | Seconds a capture may take, every attempt included, before it is abandoned; `0` means no limit | `15` |
| `ZRB_LLM_CAMERA_TOOL_ENABLED` | Give the agent a `TakePhoto` tool, so it can look through the camera on its own. Each call asks for approval, and plan mode denies it | `off` |

### Screenshot

`/screenshot [display]` attaches a capture of your screen to the next message.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_SCREENSHOT_COMMANDS` | Aliases for the screenshot command; empty leaves it out | `/screenshot, /ss` |
| `ZRB_LLM_SCREENSHOT_BACKEND` | `auto` (the platform's chain, see [Screenshot](../llm/voice-camera.md#screenshot)), `pillow`, or one program: `screencapture`, `powershell`, `powershell.exe`, `grim`, `gnome-screenshot`, `spectacle`, `scrot`, `import` | `auto` |
| `ZRB_LLM_SCREENSHOT_DISPLAY` | Screen captured when the command names none; empty is the main screen. macOS: a display number (`1` is the main one); Wayland with grim: an output name (`eDP-1`); Windows and WSL: `all` for every screen; X11: an X display (`:1`). Other programs capture what they always do | (none) |
| `ZRB_LLM_SCREENSHOT_TIMEOUT` | Seconds a capture may take, every program tried included, before it is abandoned; `0` means no limit | `15` |
| `ZRB_LLM_SCREENSHOT_TOOL_ENABLED` | Give the agent a `TakeScreenshot` tool, so it can look at your screen on its own. Each call asks for approval, and plan mode denies it | `off` |

```bash
# Hands-free with OpenAI transcription, a wake word, and replies read aloud
export ZRB_LLM_DICTATION_MODE=hands_free
export ZRB_LLM_DICTATION_BACKEND=openai
export ZRB_LLM_DICTATION_OPENAI_MODEL=gpt-4o-transcribe
export ZRB_LLM_DICTATION_WAKE_WORDS="hi,hai,hey,嗨"   # every spelling the transcriber writes
export ZRB_LLM_SPEECH_ENABLED=on
```

Every variable above can be set from `zrb_init.py` instead, since each is read when a session starts, not when zrb is imported:

```python
from zrb import CFG

# Indonesian: words to stop zrb, and the polite words a yes or a no around
# them may carry.
CFG.LLM_DICTATION_STOP_WORDS = ["berhenti", "stop", "tunggu", "sudah"]
CFG.LLM_DICTATION_POLITE_WORDS = ["tolong", "terima", "kasih", "please"]
CFG.LLM_SPEECH_APPROVAL_MESSAGE = "Boleh saya {action}{target}?"
CFG.LLM_SPEECH_APPROVAL_ACTIONS = {"Write": "menulis berkas", "*": "memakai {tool}"}
CFG.LLM_SPEECH_PROGRESS_PHRASES = {"Read": "Membaca berkas.", "*": "Memakai {tool}."}
```

From a shell, the two phrase tables are JSON:

```bash
export ZRB_LLM_SPEECH_PROGRESS_PHRASES='{"Read": "Membaca berkas.", "Shell": "Menjalankan perintah.", "*": "Memakai {tool}."}'
```
