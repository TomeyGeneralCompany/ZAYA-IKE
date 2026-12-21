"""Personal El Grande Meditation Sanctuary ("Pure Chill Teal" + ambient music).

Click into /meditation for a distraction-free El Grande chill teal screen with:
- Goal Focus (YouTube: Sith Meditation — UJ4e4XVQQcY starting at 2:36, looped)
- 5 built-in 100% offline Web Audio API ambient soundscapes
- Optional local music tracks dropped into ~/.local/share/el-grande/meditation_music/
  or chosen directly from disk.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, jsonify, send_file

bp = Blueprint("meditation_ui", __name__)

_AUDIO_EXTS = frozenset({".mp3", ".wav", ".ogg", ".m4a", ".flac", ".webm", ".aac"})
GOAL_FOCUS_YT_ID = "UJ4e4XVQQcY"
GOAL_FOCUS_YT_START = 156
GOAL_FOCUS_YT_URL = f"https://www.youtube.com/watch?v={GOAL_FOCUS_YT_ID}&t={GOAL_FOCUS_YT_START}s"


def meditation_music_dir() -> Path:
    """Return local folder where the user can drop custom chill music files."""
    env_dir = str(os.environ.get("EL_GRANDE_MEDITATION_MUSIC_DIR") or "").strip()
    if env_dir:
        base = Path(env_dir).expanduser()
    else:
        data_root = Path(os.environ.get("OUTLEAD_HOME") or (Path.home() / ".local" / "share" / "el-grande" / "outlead"))
        base = data_root / "meditation_music"
    base.mkdir(parents=True, exist_ok=True)
    return base


def list_local_tracks(music_dir: Path | None = None) -> list[dict[str, Any]]:
    """List valid audio files inside the local meditation_music directory."""
    folder = music_dir or meditation_music_dir()
    if not folder.is_dir():
        return []
    tracks: list[dict[str, Any]] = []
    for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        if entry.suffix.lower() not in _AUDIO_EXTS:
            continue
        try:
            size = entry.stat().st_size
        except OSError:
            size = 0
        tracks.append({
            "filename": entry.name,
            "title": entry.stem.replace("_", " ").replace("-", " ").strip() or entry.name,
            "size_bytes": size,
            "url": f"/api/meditation/tracks/{entry.name}",
        })
    return tracks


def resolve_local_track(filename: str, music_dir: Path | None = None) -> Path | None:
    """Safely resolve a track inside meditation_music without path traversal."""
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        return None
    folder = (music_dir or meditation_music_dir()).resolve()
    candidate = (folder / filename).resolve()
    try:
        candidate.relative_to(folder)
    except ValueError:
        return None
    if not candidate.is_file() or candidate.suffix.lower() not in _AUDIO_EXTS:
        return None
    return candidate


def render_meditation_html(music_dir: Path | None = None) -> str:
    """Render the full-viewport Pure Chill Teal Meditation Sanctuary."""
    folder = music_dir or meditation_music_dir()
    folder_label = str(folder)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Meditation · El Grande</title>
<style>
  :root {{
    --teal-bright: #00beb6;
    --teal-mid: #00a9a2;
    --teal-deep: #007d79;
    --teal-abyss: #005f5c;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 100%;
    height: 100%;
    overflow: hidden;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    color: #ffffff;
    background: radial-gradient(circle at 50% 42%, var(--teal-bright) 0%, var(--teal-mid) 46%, var(--teal-deep) 100%);
    user-select: none;
    -webkit-user-select: none;
  }}
  .teal-canvas {{
    position: fixed;
    inset: 0;
    background: radial-gradient(circle at 50% 40%, #00c7bf 0%, #00a9a2 48%, #007874 100%);
    animation: tealDrift 22s ease-in-out infinite alternate;
  }}
  @keyframes tealDrift {{
    0%   {{ filter: brightness(1.0) saturate(1.0); transform: scale(1.0); }}
    50%  {{ filter: brightness(0.95) saturate(1.06); transform: scale(1.03); }}
    100% {{ filter: brightness(1.02) saturate(0.98); transform: scale(1.0); }}
  }}
  @media (prefers-reduced-motion: reduce) {{
    .teal-canvas, .breath-orb {{ animation: none !important; }}
  }}

  /* Hidden audio-only YouTube player host so screen stays pure chill teal */
  #ytAudioHost {{
    position: fixed;
    left: -9999px;
    top: -9999px;
    width: 200px;
    height: 120px;
    opacity: 0;
    pointer-events: none;
  }}

  .top-nav {{
    position: fixed;
    top: 18px;
    left: 20px;
    right: 20px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    z-index: 20;
    transition: opacity 0.6s ease;
  }}
  .top-nav a, .top-nav button {{
    background: rgba(0, 62, 60, 0.28);
    color: rgba(255, 255, 255, 0.92);
    border: 1px solid rgba(255, 255, 255, 0.32);
    border-radius: 999px;
    padding: 8px 15px;
    font-size: 13px;
    font-weight: 650;
    text-decoration: none;
    cursor: pointer;
    backdrop-filter: blur(8px);
    transition: background 0.2s ease, transform 0.2s ease;
  }}
  .top-nav a:hover, .top-nav button:hover {{
    background: rgba(0, 48, 46, 0.48);
  }}
  .top-actions {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}

  .center-stage {{
    position: fixed;
    inset: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    z-index: 10;
    padding: 24px;
    pointer-events: none;
  }}

  .breath-wrap {{
    position: relative;
    width: 240px;
    height: 240px;
    display: flex;
    align-items: center;
    justify-content: center;
    pointer-events: auto;
    cursor: pointer;
  }}
  .breath-ring {{
    position: absolute;
    inset: 0;
    border-radius: 50%;
    border: 1.5px solid rgba(255, 255, 255, 0.34);
    background: radial-gradient(circle, rgba(255, 255, 255, 0.16) 0%, rgba(255, 255, 255, 0.03) 68%, transparent 100%);
    transform: scale(0.76);
    transition: transform 4s ease-in-out, opacity 0.6s ease;
    box-shadow: 0 0 60px rgba(0, 235, 224, 0.24);
  }}
  .breath-ring.inhale {{ transform: scale(1.16); }}
  .breath-ring.hold   {{ transform: scale(1.16); }}
  .breath-ring.exhale {{ transform: scale(0.72); }}
  .breath-ring.idle   {{ transform: scale(0.86); }}

  .play-core {{
    position: relative;
    z-index: 2;
    width: 92px;
    height: 92px;
    border-radius: 50%;
    border: 1.5px solid rgba(255, 255, 255, 0.62);
    background: rgba(0, 95, 92, 0.30);
    backdrop-filter: blur(10px);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 32px;
    cursor: pointer;
    transition: transform 0.25s ease, background 0.25s ease, opacity 0.6s ease;
    box-shadow: 0 10px 30px rgba(0, 56, 54, 0.22);
  }}
  .play-core:hover {{
    transform: scale(1.06);
    background: rgba(0, 82, 79, 0.45);
  }}

  .breath-cue {{
    margin-top: 22px;
    font-size: 16px;
    font-weight: 500;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    opacity: 0.88;
    min-height: 24px;
    text-align: center;
    transition: opacity 0.5s ease;
  }}
  .timer-readout {{
    margin-top: 6px;
    font-size: 13px;
    opacity: 0.78;
    letter-spacing: 0.06em;
    min-height: 18px;
    text-align: center;
    transition: opacity 0.5s ease;
  }}

  .dock {{
    position: fixed;
    bottom: 24px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 20;
    width: min(820px, calc(100vw - 32px));
    background: rgba(0, 68, 66, 0.34);
    border: 1px solid rgba(255, 255, 255, 0.28);
    border-radius: 20px;
    padding: 14px 18px;
    backdrop-filter: blur(14px);
    display: flex;
    flex-direction: column;
    gap: 11px;
    transition: opacity 0.6s ease, transform 0.6s ease;
  }}
  .dock-row {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    justify-content: center;
  }}
  .sound-pill {{
    background: rgba(255, 255, 255, 0.12);
    color: #fff;
    border: 1px solid rgba(255, 255, 255, 0.30);
    border-radius: 999px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 650;
    cursor: pointer;
    transition: background 0.2s ease, border-color 0.2s ease;
  }}
  .sound-pill:hover {{ background: rgba(255, 255, 255, 0.22); }}
  .sound-pill.active {{
    background: #ffffff;
    color: #006663;
    border-color: #ffffff;
  }}
  .ctrl-group {{
    display: inline-flex;
    align-items: center;
    gap: 7px;
    font-size: 12px;
    opacity: 0.92;
    background: rgba(0, 52, 50, 0.28);
    padding: 5px 11px;
    border-radius: 999px;
    border: 1px solid rgba(255, 255, 255, 0.22);
  }}
  .ctrl-group select {{
    background: transparent;
    color: #fff;
    border: none;
    font-size: 12px;
    font-weight: 650;
    outline: none;
    cursor: pointer;
  }}
  .ctrl-group select option {{ color: #111; background: #fff; }}
  .ctrl-group input[type="range"] {{
    width: 88px;
    accent-color: #ffffff;
    cursor: pointer;
  }}
  .local-hint {{
    text-align: center;
    font-size: 11px;
    opacity: 0.78;
  }}
  .local-hint code {{
    background: rgba(0, 0, 0, 0.22);
    padding: 2px 6px;
    border-radius: 4px;
  }}
  .local-hint a {{
    color: #ffffff;
    text-decoration: underline;
  }}

  /* Pure Teal Mode: literally just chill teal + music */
  body.pure-teal .top-nav,
  body.pure-teal .dock,
  body.pure-teal .play-core,
  body.pure-teal .breath-cue,
  body.pure-teal .timer-readout,
  body.pure-teal #egcb-stage {{
    opacity: 0;
    pointer-events: none;
  }}
  body.pure-teal .breath-ring.hide-in-pure {{
    opacity: 0;
  }}
  .pure-hint {{
    position: fixed;
    bottom: 14px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 25;
    font-size: 12px;
    letter-spacing: 0.06em;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.8s ease;
    color: rgba(255, 255, 255, 0.72);
  }}
  body.pure-teal.show-hint .pure-hint {{
    opacity: 1;
  }}
</style>
</head>
<body>
  <div class="teal-canvas" id="tealCanvas" title="Click to toggle controls in Pure Teal mode"></div>
  <div id="ytAudioHost" aria-hidden="true"><div id="ytPlayerMount"></div></div>

  <div class="top-nav">
    <a href="/command">← Back to El Grande</a>
    <div class="top-actions">
      <button type="button" id="btnPickFile">Load Local Audio…</button>
      <input type="file" id="localFileInput" accept="audio/*" style="display:none">
      <button type="button" id="btnPureTeal">Pure Teal Mode</button>
    </div>
  </div>

  <div class="center-stage">
    <div class="breath-wrap" id="breathWrap" title="Play / Pause meditation music">
      <div class="breath-ring idle" id="breathRing"></div>
      <button type="button" class="play-core" id="btnPlay" aria-label="Play or pause meditation music">▶</button>
    </div>
    <div class="breath-cue" id="breathCue">Tap to begin</div>
    <div class="timer-readout" id="timerReadout"></div>
  </div>

  <div class="dock" id="controlDock">
    <div class="dock-row" id="soundscapeRow">
      <button type="button" class="sound-pill active" data-mode="yt_goal">★ Goal Focus (Sith Meditation)</button>
      <button type="button" class="sound-pill" data-mode="lake">Lake Michigan Dawn</button>
      <button type="button" class="sound-pill" data-mode="teal">Deep Teal Drift</button>
      <button type="button" class="sound-pill" data-mode="rain">Pine &amp; Rain</button>
      <button type="button" class="sound-pill" data-mode="theta">Theta Focus (6 Hz)</button>
      <button type="button" class="sound-pill" data-mode="bowls">Singing Bowls</button>
    </div>

    <div class="dock-row" id="localTracksRow" style="display:none;"></div>

    <div class="dock-row">
      <label class="ctrl-group">
        Volume
        <input type="range" id="volSlider" min="0" max="100" value="65">
      </label>
      <label class="ctrl-group">
        Breath
        <select id="breathMode">
          <option value="calm" selected>Calm 4-7-8</option>
          <option value="box">Box 4-4-4-4</option>
          <option value="off">Just Teal (Off)</option>
        </select>
      </label>
      <label class="ctrl-group">
        Timer
        <select id="sleepTimer">
          <option value="0" selected>Endless</option>
          <option value="10">10 min</option>
          <option value="20">20 min</option>
          <option value="30">30 min</option>
          <option value="60">60 min</option>
        </select>
      </label>
    </div>

    <div class="local-hint">
      Space: play/pause · F: pure teal · Goal Focus source: <a href="{GOAL_FOCUS_YT_URL}" target="_blank" rel="noopener">YouTube ({GOAL_FOCUS_YT_ID} @ 2:36)</a> · Custom files: <code>{folder_label}</code>
    </div>
  </div>

  <div class="pure-hint" id="pureHint">Pure Teal Mode — click anywhere or press Esc to show controls</div>

  <audio id="localAudio" loop crossorigin="anonymous"></audio>

<script>
(function () {{
  "use strict";

  var YT_VIDEO_ID = "{GOAL_FOCUS_YT_ID}";
  var YT_START_SECONDS = {GOAL_FOCUS_YT_START};

  var ctx = null;
  var masterGain = null;
  var playing = false;
  var activeMode = "yt_goal";
  var customTrackUrl = null;
  var customTrackName = "";
  var synthNodes = [];
  var synthTimers = [];
  var breathTimer = null;
  var sleepEndMs = 0;
  var sleepInterval = null;

  var ytPlayer = null;
  var ytReady = false;
  var ytApiRequested = false;
  var ytPendingPlay = false;

  var btnPlay = document.getElementById("btnPlay");
  var breathWrap = document.getElementById("breathWrap");
  var breathRing = document.getElementById("breathRing");
  var breathCue = document.getElementById("breathCue");
  var timerReadout = document.getElementById("timerReadout");
  var volSlider = document.getElementById("volSlider");
  var breathModeSel = document.getElementById("breathMode");
  var sleepTimerSel = document.getElementById("sleepTimer");
  var btnPureTeal = document.getElementById("btnPureTeal");
  var tealCanvas = document.getElementById("tealCanvas");
  var localAudio = document.getElementById("localAudio");
  var btnPickFile = document.getElementById("btnPickFile");
  var localFileInput = document.getElementById("localFileInput");
  var localTracksRow = document.getElementById("localTracksRow");

  function currentVolPct() {{
    return Math.max(0, Math.min(100, Number(volSlider.value || 65)));
  }}

  function ensureYouTubePlayer() {{
    if (ytReady && ytPlayer) return;
    if (!ytApiRequested) {{
      ytApiRequested = true;
      window.onYouTubeIframeAPIReady = function () {{
        ytPlayer = new window.YT.Player("ytPlayerMount", {{
          height: "120",
          width: "200",
          videoId: YT_VIDEO_ID,
          playerVars: {{
            autoplay: 0,
            controls: 0,
            loop: 1,
            playlist: YT_VIDEO_ID,
            start: YT_START_SECONDS,
            playsinline: 1,
            rel: 0
          }},
          events: {{
            onReady: function () {{
              ytReady = true;
              try {{ ytPlayer.setVolume(currentVolPct()); }} catch (_) {{}}
              if (ytPendingPlay && playing && activeMode === "yt_goal" && !customTrackUrl) {{
                ytPendingPlay = false;
                playYouTubeGoalFocus();
              }}
            }},
            onStateChange: function (ev) {{
              if (ev && ev.data === 0 && playing && activeMode === "yt_goal") {{
                // Ended -> loop seamlessly from start marker
                try {{
                  ytPlayer.seekTo(YT_START_SECONDS, true);
                  ytPlayer.playVideo();
                }} catch (_) {{}}
              }}
            }},
            onError: function () {{
              if (playing && activeMode === "yt_goal") {{
                timerReadout.textContent = "YouTube unavailable offline — switching to Deep Teal Drift";
                activeMode = "teal";
                startSoundscape("teal");
              }}
            }}
          }}
        }});
      }};
      var tag = document.createElement("script");
      tag.src = "https://www.youtube.com/iframe_api";
      tag.onerror = function () {{
        if (playing && activeMode === "yt_goal") {{
          timerReadout.textContent = "Offline — switched to Deep Teal Drift";
          activeMode = "teal";
          startSoundscape("teal");
        }}
      }};
      document.head.appendChild(tag);
    }}
  }}

  function playYouTubeGoalFocus() {{
    ensureYouTubePlayer();
    if (!ytReady || !ytPlayer) {{
      ytPendingPlay = true;
      timerReadout.textContent = "Loading Goal Focus audio…";
      setTimeout(function () {{
        if (ytPendingPlay && playing && activeMode === "yt_goal" && !ytReady) {{
          ytPendingPlay = false;
          timerReadout.textContent = "YouTube offline/blocked — switched to Deep Teal Drift";
          activeMode = "teal";
          startSoundscape("teal");
        }}
      }}, 7000);
      return;
    }}
    try {{
      ytPlayer.setVolume(currentVolPct());
      var cur = 0;
      try {{ cur = ytPlayer.getCurrentTime() || 0; }} catch (_) {{ cur = 0; }}
      if (cur < 1) {{
        ytPlayer.seekTo(YT_START_SECONDS, true);
      }}
      ytPlayer.playVideo();
      if (!sleepEndMs) {{
        timerReadout.textContent = "Playing: Sith Meditation (Goal Focus)";
      }}
    }} catch (_) {{}}
  }}

  function stopYouTube() {{
    ytPendingPlay = false;
    if (ytReady && ytPlayer && typeof ytPlayer.pauseVideo === "function") {{
      try {{ ytPlayer.pauseVideo(); }} catch (_) {{}}
    }}
  }}

  function ensureAudio() {{
    if (!ctx) {{
      var AC = window.AudioContext || window.webkitAudioContext;
      ctx = new AC();
      masterGain = ctx.createGain();
      masterGain.gain.value = 0.0001;
      masterGain.connect(ctx.destination);
    }}
    if (ctx.state === "suspended") {{
      ctx.resume();
    }}
  }}

  function targetVolume() {{
    return (currentVolPct() / 100.0) * 0.55;
  }}

  function stopSynth() {{
    synthTimers.forEach(function (id) {{ clearInterval(id); clearTimeout(id); }});
    synthTimers = [];
    synthNodes.forEach(function (n) {{
      try {{ if (n.stop) n.stop(); }} catch (_) {{}}
      try {{ if (n.disconnect) n.disconnect(); }} catch (_) {{}}
    }});
    synthNodes = [];
  }}

  function createNoiseBuffer(seconds, color) {{
    var len = Math.floor(ctx.sampleRate * seconds);
    var buf = ctx.createBuffer(2, len, ctx.sampleRate);
    for (var ch = 0; ch < 2; ch++) {{
      var data = buf.getChannelData(ch);
      var b0 = 0, b1 = 0, b2 = 0, b3 = 0, b4 = 0, b5 = 0, b6 = 0;
      for (var i = 0; i < len; i++) {{
        var white = Math.random() * 2 - 1;
        if (color === "pink") {{
          b0 = 0.99886 * b0 + white * 0.0555179;
          b1 = 0.99332 * b1 + white * 0.0750759;
          b2 = 0.96900 * b2 + white * 0.1538520;
          b3 = 0.86650 * b3 + white * 0.3104856;
          b4 = 0.55000 * b4 + white * 0.5329522;
          b5 = -0.7616 * b5 - white * 0.0168980;
          data[i] = (b0 + b1 + b2 + b3 + b4 + b5 + b6 + white * 0.5362) * 0.045;
          b6 = white * 0.115926;
        }} else {{
          b0 = (b0 + 0.02 * white) / 1.02;
          data[i] = b0 * 0.65;
        }}
      }}
    }}
    return buf;
  }}

  function addPadVoice(freq, type, gainLevel, lfoRate) {{
    var osc = ctx.createOscillator();
    var filter = ctx.createBiquadFilter();
    var g = ctx.createGain();
    osc.type = type || "sine";
    osc.frequency.value = freq;
    filter.type = "lowpass";
    filter.frequency.value = 620;
    filter.Q.value = 0.7;
    g.gain.value = gainLevel;

    if (lfoRate) {{
      var lfo = ctx.createOscillator();
      var lfoGain = ctx.createGain();
      lfo.frequency.value = lfoRate;
      lfoGain.gain.value = gainLevel * 0.38;
      lfo.connect(lfoGain);
      lfoGain.connect(g.gain);
      lfo.start();
      synthNodes.push(lfo, lfoGain);
    }}

    osc.connect(filter);
    filter.connect(g);
    g.connect(masterGain);
    osc.start();
    synthNodes.push(osc, filter, g);
  }}

  function playChime(freq, duration, level) {{
    if (!ctx || !playing) return;
    var now = ctx.currentTime;
    var osc = ctx.createOscillator();
    var overtone = ctx.createOscillator();
    var g = ctx.createGain();
    var og = ctx.createGain();

    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, now);
    overtone.type = "sine";
    overtone.frequency.setValueAtTime(freq * 2.756, now);

    g.gain.setValueAtTime(0.0001, now);
    g.gain.exponentialRampToValueAtTime(level, now + 0.08);
    g.gain.exponentialRampToValueAtTime(0.0001, now + duration);

    og.gain.setValueAtTime(0.0001, now);
    og.gain.exponentialRampToValueAtTime(level * 0.22, now + 0.04);
    og.gain.exponentialRampToValueAtTime(0.0001, now + duration * 0.45);

    osc.connect(g);
    overtone.connect(og);
    og.connect(g);
    g.connect(masterGain);

    osc.start(now);
    overtone.start(now);
    osc.stop(now + duration + 0.1);
    overtone.stop(now + duration + 0.1);
  }}

  function startSoundscape(mode) {{
    stopSynth();
    stopYouTube();
    localAudio.pause();

    if (customTrackUrl) {{
      localAudio.src = customTrackUrl;
      localAudio.volume = currentVolPct() / 100.0;
      localAudio.play().catch(function () {{}});
      return;
    }}

    if (mode === "yt_goal") {{
      playYouTubeGoalFocus();
      return;
    }}

    ensureAudio();
    var now = ctx.currentTime;
    masterGain.gain.cancelScheduledValues(now);
    masterGain.gain.setValueAtTime(Math.max(0.0001, masterGain.gain.value), now);
    masterGain.gain.linearRampToValueAtTime(targetVolume(), now + 1.8);

    if (mode === "lake") {{
      [146.83, 220.0, 277.18, 329.63, 369.99].forEach(function (f, i) {{
        addPadVoice(f, i % 2 === 0 ? "sine" : "triangle", 0.095 - i * 0.012, 0.055 + i * 0.013);
      }});
      var surf = ctx.createBufferSource();
      surf.buffer = createNoiseBuffer(6, "brown");
      surf.loop = true;
      var surfFilter = ctx.createBiquadFilter();
      surfFilter.type = "lowpass";
      surfFilter.frequency.value = 340;
      var surfGain = ctx.createGain();
      surfGain.gain.value = 0.18;
      var waveLfo = ctx.createOscillator();
      var waveDepth = ctx.createGain();
      waveLfo.frequency.value = 0.09;
      waveDepth.gain.value = 0.09;
      waveLfo.connect(waveDepth);
      waveDepth.connect(surfGain.gain);
      waveLfo.start();
      surf.connect(surfFilter);
      surfFilter.connect(surfGain);
      surfGain.connect(masterGain);
      surf.start();
      synthNodes.push(surf, surfFilter, surfGain, waveLfo, waveDepth);

      var notes = [587.33, 659.25, 739.99, 880.0, 1108.73];
      var chimeId = setInterval(function () {{
        if (!playing) return;
        var f = notes[Math.floor(Math.random() * notes.length)];
        playChime(f, 5.5, 0.055);
      }}, 4600);
      synthTimers.push(chimeId);
      setTimeout(function () {{ if (playing) playChime(587.33, 5.0, 0.05); }}, 700);
    }} else if (mode === "teal") {{
      [108.0, 162.0, 216.0, 324.0, 432.0].forEach(function (f, i) {{
        addPadVoice(f, "sine", 0.11 - i * 0.016, 0.04 + i * 0.011);
      }});
      var dropNotes = [432.0, 528.0, 648.0, 864.0];
      var dropId = setInterval(function () {{
        if (!playing) return;
        playChime(dropNotes[Math.floor(Math.random() * dropNotes.length)], 6.5, 0.045);
      }}, 6200);
      synthTimers.push(dropId);
    }} else if (mode === "rain") {{
      var rain = ctx.createBufferSource();
      rain.buffer = createNoiseBuffer(5, "pink");
      rain.loop = true;
      var lp = ctx.createBiquadFilter();
      lp.type = "bandpass";
      lp.frequency.value = 900;
      lp.Q.value = 0.45;
      var rg = ctx.createGain();
      rg.gain.value = 0.36;
      rain.connect(lp);
      lp.connect(rg);
      rg.connect(masterGain);
      rain.start();
      synthNodes.push(rain, lp, rg);

      [130.81, 196.0, 246.94, 293.66].forEach(function (f, i) {{
        addPadVoice(f, "sine", 0.075 - i * 0.01, 0.05 + i * 0.01);
      }});
      var chords = [[261.63, 329.63, 392.0], [220.0, 261.63, 329.63], [174.61, 220.0, 261.63], [196.0, 246.94, 293.66]];
      var cIdx = 0;
      var chordId = setInterval(function () {{
        if (!playing) return;
        var ch = chords[cIdx % chords.length];
        cIdx++;
        ch.forEach(function (f, j) {{
          setTimeout(function () {{ if (playing) playChime(f, 5.2, 0.045); }}, j * 140);
        }});
      }}, 7000);
      synthTimers.push(chordId);
    }} else if (mode === "theta") {{
      var merger = ctx.createChannelMerger(2);
      var oscL = ctx.createOscillator();
      var oscR = ctx.createOscillator();
      var gL = ctx.createGain();
      var gR = ctx.createGain();
      oscL.type = "sine";
      oscR.type = "sine";
      oscL.frequency.value = 200.0;
      oscR.frequency.value = 206.0;
      gL.gain.value = 0.14;
      gR.gain.value = 0.14;
      oscL.connect(gL);
      oscR.connect(gR);
      gL.connect(merger, 0, 0);
      gR.connect(merger, 0, 1);
      merger.connect(masterGain);
      oscL.start();
      oscR.start();
      synthNodes.push(oscL, oscR, gL, gR, merger);

      [100.0, 150.0, 300.0].forEach(function (f, i) {{
        addPadVoice(f, "sine", 0.065 - i * 0.012, 0.035 + i * 0.01);
      }});
    }} else if (mode === "bowls") {{
      [128.0, 192.0].forEach(function (f) {{ addPadVoice(f, "sine", 0.06, 0.03); }});
      var bowlFreqs = [256.0, 288.0, 320.0, 384.0, 426.7, 512.0];
      var hitBowl = function () {{
        if (!playing) return;
        var f = bowlFreqs[Math.floor(Math.random() * bowlFreqs.length)];
        playChime(f, 9.5, 0.11);
      }};
      hitBowl();
      synthTimers.push(setInterval(hitBowl, 6500));
    }}
  }}

  function startBreathing() {{
    if (breathTimer) {{ clearTimeout(breathTimer); breathTimer = null; }}
    var mode = breathModeSel.value;
    if (mode === "off" || !playing) {{
      breathRing.className = "breath-ring idle" + (mode === "off" ? " hide-in-pure" : "");
      breathCue.textContent = playing ? (customTrackName || activeModeLabel()) : "Tap to begin";
      return;
    }}
    var steps = mode === "box"
      ? [
          {{ label: "Breathe in", cls: "inhale", ms: 4000 }},
          {{ label: "Hold", cls: "hold", ms: 4000 }},
          {{ label: "Breathe out", cls: "exhale", ms: 4000 }},
          {{ label: "Hold", cls: "idle", ms: 4000 }}
        ]
      : [
          {{ label: "Breathe in", cls: "inhale", ms: 4000 }},
          {{ label: "Hold softly", cls: "hold", ms: 7000 }},
          {{ label: "Exhale slowly", cls: "exhale", ms: 8000 }}
        ];
    var idx = 0;
    function nextStep() {{
      if (!playing || breathModeSel.value === "off") return;
      var st = steps[idx % steps.length];
      idx++;
      breathRing.style.transitionDuration = (st.ms / 1000) + "s";
      breathRing.className = "breath-ring " + st.cls;
      breathCue.textContent = st.label;
      breathTimer = setTimeout(nextStep, st.ms);
    }}
    nextStep();
  }}

  function activeModeLabel() {{
    var activeBtn = document.querySelector(".sound-pill.active");
    return activeBtn ? activeBtn.textContent : "Chill Teal";
  }}

  function configureSleepTimer() {{
    if (sleepInterval) {{ clearInterval(sleepInterval); sleepInterval = null; }}
    var mins = Number(sleepTimerSel.value || 0);
    if (!playing || mins <= 0) {{
      sleepEndMs = 0;
      if (activeMode !== "yt_goal") timerReadout.textContent = "";
      return;
    }}
    sleepEndMs = Date.now() + mins * 60000;
    sleepInterval = setInterval(function () {{
      var rem = Math.max(0, sleepEndMs - Date.now());
      var m = Math.floor(rem / 60000);
      var s = Math.floor((rem % 60000) / 1000);
      timerReadout.textContent = m + ":" + (s < 10 ? "0" : "") + s + " remaining";
      if (rem <= 15000) {{
        var frac = Math.max(0, rem / 15000);
        if (activeMode === "yt_goal" && ytReady && ytPlayer) {{
          try {{ ytPlayer.setVolume(Math.round(currentVolPct() * frac)); }} catch (_) {{}}
        }} else if (ctx && masterGain && !customTrackUrl) {{
          masterGain.gain.setTargetAtTime(0.0001, ctx.currentTime, 3.0);
        }}
      }}
      if (rem <= 0) {{
        stopPlayback();
        timerReadout.textContent = "Session complete";
      }}
    }}, 500);
  }}

  function startPlayback() {{
    playing = true;
    btnPlay.textContent = "❚❚";
    startSoundscape(activeMode);
    startBreathing();
    configureSleepTimer();
  }}

  function stopPlayback() {{
    playing = false;
    btnPlay.textContent = "▶";
    if (breathTimer) {{ clearTimeout(breathTimer); breathTimer = null; }}
    if (sleepInterval) {{ clearInterval(sleepInterval); sleepInterval = null; }}
    stopYouTube();
    localAudio.pause();
    if (ctx && masterGain) {{
      var now = ctx.currentTime;
      masterGain.gain.cancelScheduledValues(now);
      masterGain.gain.linearRampToValueAtTime(0.0001, now + 0.6);
      setTimeout(function () {{ if (!playing) stopSynth(); }}, 650);
    }} else {{
      stopSynth();
    }}
    breathRing.className = "breath-ring idle";
    breathCue.textContent = "Paused";
  }}

  function togglePlay() {{
    if (playing) stopPlayback(); else startPlayback();
  }}

  function setPureTeal(on) {{
    document.body.classList.toggle("pure-teal", on);
    if (on) {{
      document.body.classList.add("show-hint");
      setTimeout(function () {{ document.body.classList.remove("show-hint"); }}, 3200);
      if (!playing) startPlayback();
    }}
  }}

  breathWrap.addEventListener("click", function (e) {{
    e.stopPropagation();
    if (document.body.classList.contains("pure-teal")) {{
      setPureTeal(false);
      return;
    }}
    togglePlay();
  }});

  btnPureTeal.addEventListener("click", function () {{
    setPureTeal(!document.body.classList.contains("pure-teal"));
  }});

  tealCanvas.addEventListener("click", function () {{
    if (document.body.classList.contains("pure-teal")) {{
      setPureTeal(false);
    }}
  }});

  volSlider.addEventListener("input", function () {{
    var pct = currentVolPct();
    localAudio.volume = pct / 100.0;
    if (ytReady && ytPlayer && typeof ytPlayer.setVolume === "function") {{
      try {{ ytPlayer.setVolume(pct); }} catch (_) {{}}
    }}
    if (ctx && masterGain && playing && !customTrackUrl && activeMode !== "yt_goal") {{
      masterGain.gain.setTargetAtTime(targetVolume(), ctx.currentTime, 0.1);
    }}
  }});

  breathModeSel.addEventListener("change", function () {{
    startBreathing();
  }});

  sleepTimerSel.addEventListener("change", function () {{
    configureSleepTimer();
  }});

  document.querySelectorAll("#soundscapeRow .sound-pill").forEach(function (btn) {{
    btn.addEventListener("click", function () {{
      customTrackUrl = null;
      customTrackName = "";
      document.querySelectorAll(".sound-pill").forEach(function (b) {{ b.classList.remove("active"); }});
      btn.classList.add("active");
      activeMode = btn.getAttribute("data-mode") || "yt_goal";
      if (playing) {{
        startSoundscape(activeMode);
        startBreathing();
      }} else {{
        startPlayback();
      }}
    }});
  }});

  btnPickFile.addEventListener("click", function () {{
    localFileInput.click();
  }});

  localFileInput.addEventListener("change", function () {{
    var file = localFileInput.files && localFileInput.files[0];
    if (!file) return;
    customTrackUrl = URL.createObjectURL(file);
    customTrackName = file.name.replace(/\\.[^.]+$/, "");
    document.querySelectorAll(".sound-pill").forEach(function (b) {{ b.classList.remove("active"); }});
    startPlayback();
  }});

  document.addEventListener("keydown", function (e) {{
    if (e.code === "Escape" && document.body.classList.contains("pure-teal")) {{
      setPureTeal(false);
    }} else if (e.code === "Space" && e.target === document.body) {{
      e.preventDefault();
      togglePlay();
    }} else if ((e.key === "f" || e.key === "F") && e.target === document.body) {{
      setPureTeal(!document.body.classList.contains("pure-teal"));
    }}
  }});

  // Pre-warm YouTube IFrame API quietly so tapping Play starts Goal Focus instantly
  ensureYouTubePlayer();

  // Load any custom local tracks from ~/.local/share/el-grande/meditation_music/
  fetch("/api/meditation/tracks")
    .then(function (r) {{ return r.json(); }})
    .then(function (data) {{
      var tracks = (data && data.tracks) || [];
      if (!tracks.length) return;
      localTracksRow.style.display = "flex";
      tracks.forEach(function (t) {{
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "sound-pill";
        btn.textContent = "♪ " + t.title;
        btn.addEventListener("click", function () {{
          customTrackUrl = t.url;
          customTrackName = t.title;
          document.querySelectorAll(".sound-pill").forEach(function (b) {{ b.classList.remove("active"); }});
          btn.classList.add("active");
          startPlayback();
        }});
        localTracksRow.appendChild(btn);
      }});
    }})
    .catch(function () {{}});
}})();
</script>
</body>
</html>
"""


@bp.route("/meditation")
def meditation_page():
    return Response(render_meditation_html(), mimetype="text/html; charset=utf-8")


@bp.route("/api/meditation/tracks")
def meditation_tracks_api():
    folder = meditation_music_dir()
    return jsonify({
        "ok": True,
        "music_dir": str(folder),
        "tracks": list_local_tracks(folder),
    })


@bp.route("/api/meditation/tracks/<path:filename>")
def meditation_track_file(filename: str):
    path = resolve_local_track(filename)
    if path is None:
        return jsonify({"ok": False, "error": "Track not found."}), 404
    return send_file(path)
