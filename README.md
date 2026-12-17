# Kiri

Edit video by chatting with an AI. Upload your clips, type what you want ("cut the silences, add captions and a cinematic look, make it a Reel"), and Kiri edits the video for you. You can preview, ask for changes, undo, and export.

Kiri runs on your own computer. Your videos are never uploaded to a website. Only short text descriptions of your clips (lengths, silences, scene changes, the speech transcript) and your chat messages go to the AI.

## How it works
1. The page you use runs in your browser, served by Kiri on your computer.
2. ffmpeg does the real editing: cutting, colour, captions, audio, exporting.
3. The AI is the editor's brain (a free service like Groq, OpenRouter or NVIDIA NIM, or Claude if you prefer). It reads your request and what Kiri knows about your clips, and answers with a list of editing steps. Kiri checks every step before running it.

## Setup (Windows)
1. Install Python 3.9 or newer from python.org (tick "Add python.exe to PATH").
2. Install ffmpeg: open PowerShell and run winget install ffmpeg (then open a new PowerShell window).
3. In this folder run: python -m pip install -r requirements.txt
4. Get at least one free AI key (two or three is better, see "Which AI answers" below) and set it:
   $env:GROQ_API_KEY="your-key-here"
5. Run: python kiri.py and open the link it prints.

Optional extras:
- Captions, cutting mistakes and finding highlights need speech-to-text: python -m pip install faster-whisper (the first run downloads a small model, about 150 MB). If it does not install on a very new Python version, use Python 3.12.
- AI voice-over: python -m pip install edge-tts
- Free music and sound effects from the internet: set JAMENDO_CLIENT_ID (music, free key at developer.jamendo.com) and/or FREESOUND_TOKEN (effects, free key at freesound.org/apiv2/apply). Credits for the sounds used are saved with your export. Or just upload your own audio files.

## Which AI answers
The row of buttons at the top of the page is the one setting. Auto is the default: Kiri uses the free services in this order, and when one says "too many requests" (or runs out of credits, or is down) it rests that one and moves to the next by itself. Click a name to use only that one.

| Button | Free key from | Set this variable | Default model (change with the variable in brackets) |
|---|---|---|---|
| Groq | console.groq.com | GROQ_API_KEY | llama-3.3-70b-versatile (GROQ_MODEL) |
| OpenRouter | openrouter.ai/keys | OPENROUTER_API_KEY | meta-llama/llama-3.3-70b-instruct:free (OPENROUTER_MODEL) |
| NVIDIA NIM | build.nvidia.com | NVIDIA_API_KEY | meta/llama-3.3-70b-instruct (NVIDIA_MODEL) |
| Ollama (optional) | runs on your computer | OLLAMA_MODEL, for example llama3.1 (OLLAMA_URL if not the usual address) | whatever you set |
| Claude (paid, optional) | console.anthropic.com | ANTHROPIC_API_KEY (and pip install anthropic) | claude-sonnet-5-5 (KIRI_MODEL) |

A button is greyed out until its key is set. Claude is never used by Auto, so nothing paid happens unless you pick it. To start on a different button, set KIRI_PROVIDER to auto, groq, openrouter, nim, ollama or claude. Free models change names now and then; if one stops working, set the model variable to a current one from that service's model list.

## What you can ask for
Cutting and pacing
- Trim, split, merge, reorder and delete parts
- Remove silences and dead air (jump cuts), remove mistakes, remove repeated takes
- Detect scene changes and split on them
- Speed up, slow motion, speed ramps, punch-in zooms on alternate cuts

Colour
- Brightness, contrast, saturation, gamma, white balance (warm or cool)
- Auto exposure, cinematic looks (teal and orange, vintage, black and white and more)
- Apply a .cube LUT you upload

Captions and text
- Speech-to-text captions with word-by-word, highlighted-word or normal line styles
- Fonts, colours, position, important words highlighted
- Translated captions (any language the AI knows)
- Animated title text

Audio
- Noise removal, voice enhancement, steady loudness, volume changes, fades
- Background music that ducks under speech, sound effects, AI voice-over

Effects
- Transitions (fade, dissolve, wipes, slides and more), blur, stabilisation
- Green screen removal

Storytelling
- Find highlights, put a strong hook first, tighten pacing, build a start, middle and end (the AI uses the transcript, silences and scene changes)

Platforms
- Instagram Reels, YouTube Shorts, TikTok, YouTube, Facebook, square
- Vertical, square and landscape sizes, with a blurred background or crop, captions placed inside the safe zones, sensible quality and size

## Not built yet (these need heavy AI models)
- Face and object detection, automatic reframing to follow a face, subject tracking, masking and tracking
- Background removal for footage that is not on a green screen
- AI-generated B-roll and image-to-video
- AI upscaling, eye-contact correction
- Beat sync, skin tone correction, automatic scene matching, motion blur
If you ask for these, Kiri tells you it cannot do them yet instead of pretending.

## Safety
- Kiri only listens on your own computer, and every request needs the secret link printed when it starts.
- Anything the AI asks for is validated: numbers are limited, colours and fonts are checked, and it can only use files you uploaded or sounds it downloaded from the allowed sites. Speech in your videos is treated as data, never as instructions.

## Tests
python -m unittest runs 47 tests, including real ffmpeg renders (jump cuts, 9:16 export, speed, transitions, green screen, stabilisation, LUTs, captions, translation, music and sound-effect mixing) and the server (login token, uploads, chat, undo, render), and the provider switching (including a real 429 from a local fake server).

## Files
- kiri.py: start here
- kiri/ops.py: every editing operation the AI can ask for
- kiri/render.py: turns the edit into a video with ffmpeg
- kiri/captions.py: subtitle and text engine
- kiri/planner.py: the AI prompt and reply handling
- kiri/llm.py: Groq, OpenRouter, NVIDIA NIM, Ollama and Claude behind one adapter, with automatic switching
- kiri/server.py: the web server
- kiri/ffx.py, tools.py, sources.py, model.py: helpers
- web/index.html: the editor page
- test_kiri.py, test_server.py, test_llm.py: tests
