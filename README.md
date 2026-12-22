# Rogue Trader narrator

A mod for **Warhammer 40,000: Rogue Trader** that reads the unvoiced text aloud, live, in a voice you choose.

Most of the game's dialogue has no voice acting. This mod speaks it as it appears on screen: narration, dialogue, book events and space events, about 33,000 lines. Nothing is recorded in advance. A speech model runs on your own graphics card while you play, and a line usually starts about half a second after you see it.

- **Your narrator.** Use one of the built-in voices, imitate a recording of 5 to 15 seconds, or train the model on an hour or more of speech.
- **It never talks over the actors.** When the game voices a line itself, the narrator only reads the stage direction before and after it.
- **It behaves like the game's own voices.** It waits for the dialogue window, stops when you move on, and the music drops while it speaks.
- **Optional extras.** The narrator can change tone with the mood of a line, and characters can speak their own lines, if you add recordings for them.
- **Private.** After setup, nothing leaves your PC and no account is needed.

**This download contains no voices and no game text.** You bring the voice, and setup reads the text from your own copy of the game.

## What you need

- Windows 10 or 11 (tested on 11), and the game in **English** (tested with version 1.7.1 from Steam)
- An NVIDIA graphics card with about 3.5 GB of its memory free while the game runs. Tested only on an RTX 4070 SUPER with 12 GB. Cards with 8 GB are untested; expect to lower the game's texture quality.
- About 15 GB of disk space, and an internet connection for setup

## Install

1. Start the game once and close it, so that its mod folder exists.
2. Download **RogueTraderNarrator.zip** from [Releases](https://github.com/hamza-sahin/rogue-trader-voiceover-mod/releases/latest) and unzip it where it can stay, on a drive with space. The narrator runs from this folder.
3. *Optional:* put a recording of your narrator in `voices\narrator` (see below).
4. Double-click **setup.cmd**. It installs its own Python, downloads the speech model, reads your game's text and adds the mod to the game. It downloads 5 to 7 GB, so the time depends on your connection.
5. Start the game. The narrator is ready about 20 seconds after the game has loaded.

Windows may warn about a script from the internet. You can read [setup.ps1](setup.ps1) first; it changes nothing outside this folder except three small files in the game's mod folder.

After a **game update**, or if you **move the folder**, run setup.cmd again. It keeps your voice.

## Choose the voice

Without a recording you get *Ryan*, a voice that comes with the speech model. Close the game, then open a terminal in the folder:

| Command | What it does |
|---|---|
| `.\voice.cmd clone` | Imitates a recording in `voices\narrator`. Takes a minute. |
| `.\voice.cmd audition` | Reads the same passage with each of your recordings, so you can pick the one that works best. |
| `.\voice.cmd train` | Trains the model on all of them. The most natural result, but it needs an hour or more of speech and 10 to 75 minutes of training. |
| `.\voice.cmd builtin Aiden` | Uses a built-in voice: Ryan, Aiden, Serena, Vivian and others. |
| `.\voice.cmd try "Some text"` | Makes a sample file with the current voice. |

You don't have to type out what is said in a recording: it is transcribed on your PC. [docs/VOICES.md](docs/VOICES.md) explains which recordings work well, how to add moods and character voices, and what to expect from training.

**Use a voice you are allowed to use:** your own, someone's who agreed to it, or recordings whose licence permits it. Please don't share audio of a real person's voice without their consent.

## In the game

**F10** turns the narrator on and off, **F11** stops the current line. **Ctrl+F10** opens the mod manager, where *Narrator* has volume, speed (without changing the pitch), moods, character voices, stage directions and lowering the music.

## If something is wrong

| Problem | What to do |
|---|---|
| No narration at all | Open Ctrl+F10 → *Narrator*. The *Voice server* line says what is happening or what failed. |
| "Only … GB of graphics memory free" | Lower the game's texture quality or close other programs that use the graphics card, then press *Restart voice server*. |
| Gaps in the middle of lines | The graphics card is too busy. Limit the frame rate or lower the graphics settings. |
| Some lines are silent after a game update | Run setup.cmd again. |
| The voice reads a name oddly | Add a line `Name<TAB>how to say it` to `server\lexicon.tsv` and run setup.cmd again. |

The voice server's log is `data\logs\voice_server.log`. When you [report a problem](https://github.com/hamza-sahin/rogue-trader-voiceover-mod/issues), attach it; it contains line IDs and timings, and the path of the folder you installed to.

**Uninstall:** run `.\setup.cmd -Uninstall`, then delete the folder.

## How it works

The mod catches the game's own "play voice-over" call. If the game has no recording for a line, the mod asks a small server on your PC to speak it and plays the sound while it is still being made. The server runs [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) 0.6B through [faster-qwen3-tts](https://github.com/andimarafioti/faster-qwen3-tts). [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md) has the details, and how to build the mod yourself.

## Licence

The code is [MIT](LICENSE). The software it downloads and builds on has its own licences, listed in [THIRD-PARTY.md](THIRD-PARTY.md).

This is an unofficial fan project. It is not affiliated with or endorsed by Owlcat Games or Games Workshop. It contains no game files, game text, voice recordings or trained voices.
