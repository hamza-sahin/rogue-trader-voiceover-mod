# How it works

```
game ── PlayVoiceOver ──> mod (plugin/, C#) ── line name, speaker ──> voice server (server/, Python)
                               ^                                              │
                               └────────── 24 kHz audio, as it is made ───────┘
```

## The mod

Every dialogue, book and space-event cue goes through `VoiceOverPlayer.PlayVoiceOver`, voiced or not. A Harmony patch there is the only decision point:

- **the game has no recording:** ask the server for the line, play it, and hand the game a status object timed to it, so the game waits as it does for its own voices;
- **the game has one:** the actor plays. Stage direction before it is read first, stage direction after it is read when the actor is done;
- **anything else, or the server isn't ready:** the game carries on as if the mod weren't there.

Lines from a dialogue start only once its window is on screen, and pause while it is hidden. Playback has its own output with time-stretching and a limiter. To lower the music, the mod plays a silent sound on the bus the game uses for recorded dialogue, so the game's sound engine does the ducking itself. No game file is changed.

## The line list

`server/build_lines.py` reads Owlcat's modding kit (`Modding/WhRtModificationTemplate.tar`, part of the game) and the English texts, and writes `data/lines.jsonl`. Lines with more than one form (the character's gender, conditions) get one entry each; the mod picks the one closest to the text on screen. Your character's name is read as "Lord Captain".

## The voice server

`server/live_server.py` starts and ends with the game and listens on 127.0.0.1 only. It reads one line at a time and drops it as soon as you move on.

- **Long lines** are read a few sentences at a time, because the model is most reliable under 15 seconds. The pieces are matched in loudness.
- **`fast_decode.py`** runs each 80 ms of speech as a single piece of GPU work. The speech is identical to the library's own, but a busy game holds it up less. `tools/check_decode.py` checks this.
- **Moods** come from `mood_worker.py`, a classifier on the processor, with rules in `Director` that keep the voice from swinging line by line. `server/mood_labels.tsv` has the labels it learns from: line IDs and moods, no text.
- **Training** (`train.py`) is based on Qwen's script, with changes that let it fit in 12 GB and match how the model is used when it speaks. They are listed at the top of the file.

## Build it yourself

You need the .NET SDK and the game.

```powershell
$env:RTGame = 'E:\Games\Warhammer 40,000 Rogue Trader'   # only if it isn't in Steam's default folder
dotnet build plugin -c Release
.\setup.cmd
```

`tools\build_release.ps1` makes the zip.
