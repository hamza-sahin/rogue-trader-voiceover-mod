# Voices

Close the game before running any of these commands: both need the graphics card.

## Recordings that work

Put them in `voices\narrator` as wav, mp3, flac or ogg.

- **One person, nothing else.** No music, echo or background noise. The model copies the room as well as the voice.
- **The way you want the narrator to sound.** A calm, slow recording gives a calm, slow narrator.
- **English**, like the game's text.

If you have a transcript, save it as a `.txt` file with the recording's name (`chapter1.wav`, `chapter1.txt`), or write a `metadata.csv` with one `file name|text` per line. Everything without a transcript is transcribed on your PC with Whisper (a 1.6 GB download the first time). Recordings over 15 seconds are cut at sentence ends by themselves, so a long file is fine.

## Clone: from one recording

```
.\voice.cmd clone
```

The narrator imitates one clip. By default that is the one closest to 10 seconds; a file named `reference.wav` is always preferred, and `.\voice.cmd clone chapter1` picks one by name.

Which clip you choose matters more than anything else. If you have several, run

```
.\voice.cmd audition
```

It reads the same passage with up to 20 of them and puts the results in `data\samples\audition`. Listen, then clone the best one.

## Train: from many recordings

```
.\voice.cmd train
```

This teaches the model how the person speaks, not only how they sound. It is what made the biggest difference in naturalness for this mod.

- **How much speech:** the voice this was developed with had 12.8 hours. Additional voices trained on top of it did well with 40 to 70 minutes each. A new voice with less than an hour has not been tested, so compare it with a clone.
- **How long:** by default about two passes over your recordings, at least 10 and at most 75 minutes on an RTX 4070 SUPER. `.\voice.cmd train 40` sets the minutes yourself.
- **Graphics memory:** made for 12 GB. It has not been tried with less.
- **More is not always better.** Training too long makes the voice worse. That is why two versions are saved, one from two thirds of the way (`…-early`). Samples of both are in `data\samples`; `.\voice.cmd use NAME` switches between them.

If you start the game during training, it saves what it has and stops.

Each trained voice takes 2.5 GB in `models`. Delete the folders you don't use.

## Moods (optional)

A small classifier can judge the tone of each line and switch to a matching recording. Add one recording per mood, 5 to 15 seconds long, in the narrator's voice:

```
voices\narrator\moods\rage.wav
voices\narrator\moods\menace.wav
voices\narrator\moods\disgust.wav
voices\narrator\moods\tense.wav
voices\narrator\moods\sad.wav
voices\narrator\moods\warm.wav
```

You can leave some out: the narrator then uses only the moods you recorded, and reads everything else in the normal voice. If you have just one of *rage* and *menace*, it covers all angry lines. Then run `clone` or `train` again. The first time, the classifier is made on your PC, which takes a few minutes.

It is careful rather than eager: on lines it had not seen, it gave a wrong mood to about 4 in 100 and caught about half of the emotional ones. It judges one line at a time as you play. You can switch it off in the mod's settings.

## Characters (optional)

A character can speak their own lines while the narrator reads the rest. Make a folder with the character's **first name** and put recordings of the voice you want for them inside, for example `voices\abelard`. Then run `clone` or `train` again.

This only affects lines the game doesn't voice. The mod doesn't extract voices from the game, and neither the actors nor the studio have agreed to have theirs copied.

## Pronunciation

`server\lexicon.tsv` holds respellings: the word, a tab, and how to say it. Run setup.cmd afterwards.
