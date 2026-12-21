"""Personal El Grande floating cloud companion ("Cloudie").

Self-contained, zero-dependency vanilla JS + 3D-shaded SVG floating cloud buddy
that gently drifts around the screen margins, tracks your cursor with soft oval
eyes, blinks naturally, giggles/squishes when poked, naps when idle, can be
dragged anywhere, and can be tucked into the corner with one click.

Personal El Grande build only.
"""
from __future__ import annotations

import re

CLOUD_BUDDY_TAG = '<script src="/cloud-buddy.js" defer></script>'
_BODY_CLOSE_RE = re.compile(r"</body>", re.IGNORECASE)


def inject_cloud_buddy(html_text: str) -> str:
    """Idempotently inject the cloud companion script tag before </body>."""
    if not html_text or "/cloud-buddy.js" in html_text:
        return html_text
    if not _BODY_CLOSE_RE.search(html_text):
        return html_text
    return _BODY_CLOSE_RE.sub(CLOUD_BUDDY_TAG + "\n</body>", html_text, count=1)


CLOUD_BUDDY_JS = r"""(function () {
  "use strict";
  if (window.__egCloudBuddyMounted) return;
  if (!document.body) return;
  window.__egCloudBuddyMounted = true;

  var STORAGE_KEY = "eg_cloud_buddy_state_v1";
  var CALM_NOTES = [
    "deep breath.",
    "one thing at a time.",
    "we're good.",
    "all systems chill.",
    "you've got this.",
    "no rush.",
    "steady wins.",
    "*soft cloud puff*",
    "still right here.",
    "everything's fine."
  ];

  var reducedMotion = false;
  try {
    reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch (_) {}

  function loadState() {
    try {
      var raw = window.localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : {};
    } catch (_) {
      return {};
    }
  }

  function saveState(patch) {
    try {
      var cur = loadState();
      for (var k in patch) {
        if (Object.prototype.hasOwnProperty.call(patch, k)) cur[k] = patch[k];
      }
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(cur));
    } catch (_) {}
  }

  var saved = loadState();
  var tucked = Boolean(saved.tucked);

  // Styles scoped with unique egcb- prefix so nothing clashes with El Grande CSS
  var style = document.createElement("style");
  style.textContent = [
    "#egcb-stage{position:fixed;inset:0;pointer-events:none;z-index:2147483000;overflow:hidden;}",
    "#egcb-actor{position:fixed;left:0;top:0;width:82px;height:86px;pointer-events:auto;cursor:grab;user-select:none;-webkit-user-select:none;touch-action:none;will-change:transform;filter:drop-shadow(0 10px 18px rgba(15,23,42,0.28));}",
    "#egcb-actor.egcb-dragging{cursor:grabbing;filter:drop-shadow(0 18px 26px rgba(15,23,42,0.36));}",
    "#egcb-actor.egcb-hidden{display:none;}",
    "#egcb-svg{width:82px;height:78px;display:block;overflow:visible;transform-origin:50% 62%;}",
    "#egcb-shadow{width:46px;height:9px;margin:-4px auto 0;border-radius:999px;background:radial-gradient(ellipse at center,rgba(15,23,42,0.28) 0%,rgba(15,23,42,0) 72%);transform-origin:center;pointer-events:none;}",
    "#egcb-bubble{position:absolute;left:50%;bottom:84px;transform:translateX(-50%) translateY(6px) scale(0.92);opacity:0;pointer-events:none;white-space:nowrap;background:rgba(15,23,42,0.88);color:#f8fafc;border:1px solid rgba(255,255,255,0.22);border-radius:14px;padding:5px 11px;font:600 12px/1.2 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;letter-spacing:0.01em;box-shadow:0 8px 20px rgba(0,0,0,0.28);transition:opacity .22s ease,transform .22s ease;}",
    "#egcb-bubble.egcb-show{opacity:1;transform:translateX(-50%) translateY(0) scale(1);}",
    "#egcb-tuck-btn{position:absolute;top:-4px;right:-4px;width:20px;height:20px;border-radius:999px;border:1px solid rgba(15,23,42,0.2);background:rgba(255,255,255,0.92);color:#334155;font:700 13px/18px sans-serif;text-align:center;padding:0;cursor:pointer;opacity:0;transform:scale(0.8);transition:opacity .18s ease,transform .18s ease,background .15s ease;box-shadow:0 2px 6px rgba(0,0,0,0.18);}",
    "#egcb-actor:hover #egcb-tuck-btn,#egcb-tuck-btn:focus{opacity:1;transform:scale(1);}",
    "#egcb-tuck-btn:hover{background:#ffffff;color:#0f172a;}",
    "#egcb-restore{position:fixed;right:16px;bottom:16px;z-index:2147483001;width:40px;height:40px;border-radius:999px;border:1px solid rgba(255,255,255,0.35);background:rgba(15,23,42,0.72);backdrop-filter:blur(6px);cursor:pointer;display:none;align-items:center;justify-content:center;padding:0;box-shadow:0 6px 18px rgba(0,0,0,0.28);transition:transform .18s ease,background .18s ease;}",
    "#egcb-restore.egcb-visible{display:flex;}",
    "#egcb-restore:hover{transform:scale(1.08);background:rgba(15,23,42,0.9);}",
    ".egcb-spark{position:absolute;left:50%;top:34%;pointer-events:none;font-size:13px;line-height:1;animation:egcb-float-up .95s ease-out forwards;}",
    ".egcb-zzz{position:absolute;left:68%;top:8%;pointer-events:none;font:700 12px/1 'Segoe UI',sans-serif;color:rgba(255,255,255,0.9);text-shadow:0 1px 4px rgba(15,23,42,0.55);animation:egcb-zzz-rise 2.4s ease-out forwards;}",
    "@keyframes egcb-float-up{0%{opacity:0;transform:translate(0,0) scale(0.5);}20%{opacity:1;}100%{opacity:0;transform:translate(var(--dx,0px),var(--dy,-34px)) scale(1.15);}}",
    "@keyframes egcb-zzz-rise{0%{opacity:0;transform:translate(0,4px) scale(0.75);}25%{opacity:0.95;}100%{opacity:0;transform:translate(16px,-30px) scale(1.15);}}",
    "@media print{#egcb-stage,#egcb-restore{display:none!important;}}"
  ].join("\n");
  document.head.appendChild(style);

  var stage = document.createElement("div");
  stage.id = "egcb-stage";
  stage.setAttribute("aria-hidden", "true");

  var actor = document.createElement("div");
  actor.id = "egcb-actor";
  actor.title = "Click to say hi · Drag to move · Right-click to tuck away";

  // Glossy 3D plush white cloud puff with soft cool lavender under-shading & expressive oval eyes
  var svgNS = "http://www.w3.org/2000/svg";
  var svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("id", "egcb-svg");
  svg.setAttribute("viewBox", "0 0 120 112");

  svg.innerHTML = [
    "<defs>",
    '  <radialGradient id="egcbBodyGrad" cx="38%" cy="28%" r="68%" fx="32%" fy="22%">',
    '    <stop offset="0%" stop-color="#ffffff"/>',
    '    <stop offset="56%" stop-color="#f5f8ff"/>',
    '    <stop offset="84%" stop-color="#dfe8fc"/>',
    '    <stop offset="100%" stop-color="#c6d5f6"/>',
    "  </radialGradient>",
    '  <radialGradient id="egcbLobeHighlight" cx="35%" cy="28%" r="55%">',
    '    <stop offset="0%" stop-color="#ffffff" stop-opacity="0.96"/>',
    '    <stop offset="65%" stop-color="#ffffff" stop-opacity="0.18"/>',
    '    <stop offset="100%" stop-color="#ffffff" stop-opacity="0"/>',
    "  </radialGradient>",
    '  <radialGradient id="egcbRimShade" cx="62%" cy="76%" r="60%">',
    '    <stop offset="0%" stop-color="#a8bce8" stop-opacity="0.34"/>',
    '    <stop offset="100%" stop-color="#a8bce8" stop-opacity="0"/>',
    "  </radialGradient>",
    '  <radialGradient id="egcbCheekGrad" cx="50%" cy="50%" r="50%">',
    '    <stop offset="0%" stop-color="#ff8fab" stop-opacity="0.62"/>',
    '    <stop offset="100%" stop-color="#ff8fab" stop-opacity="0"/>',
    "  </radialGradient>",
    '  <filter id="egcbSoft" x="-15%" y="-15%" width="130%" height="130%">',
    '    <feDropShadow dx="0" dy="3" stdDeviation="2.5" flood-color="#1e293b" flood-opacity="0.16"/>',
    "  </filter>",
    "</defs>",
    '<g id="egcb-cloud-body" filter="url(#egcbSoft)">',
    // Organic 6-lobe puffy cloud silhouette closely matching the plush 3D cloud dot vibe
    '  <path d="M56 14 C68 12, 79 19, 83 29 C94 31, 104 41, 103 54 C108 65, 102 80, 90 85 C87 96, 74 103, 61 99 C51 105, 36 102, 30 92 C18 90, 11 78, 15 66 C8 56, 11 41, 22 36 C25 23, 39 14, 56 14 Z" fill="url(#egcbBodyGrad)"/>',
    // Soft upper-left glossy volume lobes
    '  <ellipse cx="47" cy="30" rx="22" ry="15" fill="url(#egcbLobeHighlight)"/>',
    '  <ellipse cx="32" cy="49" rx="16" ry="13" fill="url(#egcbLobeHighlight)" opacity="0.65"/>',
    '  <ellipse cx="75" cy="40" rx="16" ry="12" fill="url(#egcbLobeHighlight)" opacity="0.5"/>',
    // Subtle lower-right cushion shade
    '  <path d="M56 14 C68 12, 79 19, 83 29 C94 31, 104 41, 103 54 C108 65, 102 80, 90 85 C87 96, 74 103, 61 99 C51 105, 36 102, 30 92 C18 90, 11 78, 15 66 C8 56, 11 41, 22 36 C25 23, 39 14, 56 14 Z" fill="url(#egcbRimShade)"/>',
    "</g>",
    '<g id="egcb-face">',
    // Rosy cheeks (opacity smoothly animated on hover/pet)
    '  <ellipse id="egcb-cheek-l" cx="34" cy="65" rx="9" ry="5.2" fill="url(#egcbCheekGrad)" opacity="0.22"/>',
    '  <ellipse id="egcb-cheek-r" cx="76" cy="65" rx="9" ry="5.2" fill="url(#egcbCheekGrad)" opacity="0.22"/>',
    // Awake oval glossy eyes
    '  <g id="egcb-eyes-open">',
    '    <g id="egcb-eye-l" transform="translate(46 55)">',
    '      <ellipse cx="0" cy="0" rx="5.2" ry="9.2" fill="#14161e"/>',
    '      <ellipse cx="-1.6" cy="-3.4" rx="1.6" ry="2.5" fill="#ffffff" opacity="0.82"/>',
    "    </g>",
    '    <g id="egcb-eye-r" transform="translate(65 54.5)">',
    '      <ellipse cx="0" cy="0" rx="5.2" ry="9.2" fill="#14161e"/>',
    '      <ellipse cx="-1.6" cy="-3.4" rx="1.6" ry="2.5" fill="#ffffff" opacity="0.82"/>',
    "    </g>",
    "  </g>",
    // Happy curved ^ ^ eyes (when clicked/petted)
    '  <g id="egcb-eyes-happy" opacity="0">',
    '    <path d="M40 57 Q46 47 52 57" fill="none" stroke="#14161e" stroke-width="3.6" stroke-linecap="round"/>',
    '    <path d="M59 56.5 Q65 46.5 71 56.5" fill="none" stroke="#14161e" stroke-width="3.6" stroke-linecap="round"/>',
    "  </g>",
    // Sleepy closed - - eyes (when idle)
    '  <g id="egcb-eyes-sleep" opacity="0">',
    '    <path d="M41 56 Q46 60 51 56" fill="none" stroke="#1e2230" stroke-width="3.1" stroke-linecap="round"/>',
    '    <path d="M60 55.5 Q65 59.5 70 55.5" fill="none" stroke="#1e2230" stroke-width="3.1" stroke-linecap="round"/>',
    "  </g>",
    "</g>"
  ].join("\n");

  var shadow = document.createElement("div");
  shadow.id = "egcb-shadow";

  var bubble = document.createElement("div");
  bubble.id = "egcb-bubble";

  var tuckBtn = document.createElement("button");
  tuckBtn.id = "egcb-tuck-btn";
  tuckBtn.type = "button";
  tuckBtn.title = "Tuck cloud buddy into corner";
  tuckBtn.textContent = "–";

  actor.appendChild(bubble);
  actor.appendChild(tuckBtn);
  actor.appendChild(svg);
  actor.appendChild(shadow);
  stage.appendChild(actor);
  document.body.appendChild(stage);

  // Minimal corner restore button when tucked away
  var restoreBtn = document.createElement("button");
  restoreBtn.id = "egcb-restore";
  restoreBtn.type = "button";
  restoreBtn.title = "Wake up Cloudie";
  restoreBtn.innerHTML = '<svg width="24" height="22" viewBox="0 0 120 112" aria-hidden="true"><path d="M56 14 C68 12, 79 19, 83 29 C94 31, 104 41, 103 54 C108 65, 102 80, 90 85 C87 96, 74 103, 61 99 C51 105, 36 102, 30 92 C18 90, 11 78, 15 66 C8 56, 11 41, 22 36 C25 23, 39 14, 56 14 Z" fill="#f5f8ff"/><ellipse cx="46" cy="55" rx="5.5" ry="9" fill="#14161e"/><ellipse cx="65" cy="54.5" rx="5.5" ry="9" fill="#14161e"/></svg>';
  document.body.appendChild(restoreBtn);

  var faceEl = svg.querySelector("#egcb-face");
  var eyesOpenEl = svg.querySelector("#egcb-eyes-open");
  var eyesHappyEl = svg.querySelector("#egcb-eyes-happy");
  var eyesSleepEl = svg.querySelector("#egcb-eyes-sleep");
  var eyeL = svg.querySelector("#egcb-eye-l");
  var eyeR = svg.querySelector("#egcb-eye-r");
  var cheekL = svg.querySelector("#egcb-cheek-l");
  var cheekR = svg.querySelector("#egcb-cheek-r");

  function setTucked(next) {
    tucked = Boolean(next);
    actor.classList.toggle("egcb-hidden", tucked);
    restoreBtn.classList.toggle("egcb-visible", tucked);
    saveState({ tucked: tucked });
  }
  setTucked(tucked);

  tuckBtn.addEventListener("click", function (ev) {
    ev.stopPropagation();
    setTucked(true);
  });
  restoreBtn.addEventListener("click", function () {
    setTucked(false);
    triggerHappy(true);
  });
  actor.addEventListener("contextmenu", function (ev) {
    ev.preventDefault();
    setTucked(true);
  });

  // Physics & animation state
  var vw = window.innerWidth || 1280;
  var vh = window.innerHeight || 800;
  var W = 82, H = 86;

  function clampPos(px, py) {
    var margin = 16;
    return {
      x: Math.max(margin, Math.min(vw - W - margin, px)),
      y: Math.max(margin + 12, Math.min(vh - H - margin, py))
    };
  }

  // Pick cozy edge/corner waypoints so Cloudie never parks in the middle of forms/tables
  function pickWaypoint() {
    var margin = 22;
    var spots = [
      { x: vw - W - margin, y: vh - H - margin },                // bottom-right
      { x: vw - W - margin - 26, y: vh - H - 150 },              // lower-right edge
      { x: vw - W - margin - 12, y: Math.max(84, vh * 0.28) },   // upper-right edge
      { x: vw - W - margin - 140, y: vh - H - margin - 8 },      // bottom right-center
      { x: margin + 8, y: vh - H - margin - 12 },                // bottom-left
      { x: vw - W - margin - 14, y: 76 }                         // top-right corner
    ];
    // Pick one meaningfully away from current position
    var choices = spots.filter(function (s) {
      var dx = s.x - x, dy = s.y - y;
      return Math.hypot(dx, dy) > 90;
    });
    var pool = choices.length ? choices : spots;
    var picked = pool[Math.floor(Math.random() * pool.length)];
    // Small organic jitter
    return clampPos(
      picked.x + (Math.random() - 0.5) * 34,
      picked.y + (Math.random() - 0.5) * 28
    );
  }

  var initPos = clampPos(
    typeof saved.x === "number" ? saved.x : vw - W - 26,
    typeof saved.y === "number" ? saved.y : vh - H - 28
  );
  var x = initPos.x, y = initPos.y;
  var vx = 0, vy = 0;
  var tx = x, ty = y;

  var mouseX = vw * 0.5, mouseY = vh * 0.5;
  var lastMouseMove = performance.now();
  var faceX = 0, faceY = 0;

  var isHover = false;
  var isDragging = false;
  var dragMoved = false;
  var dragOffsetX = 0, dragOffsetY = 0;
  var dragStartX = 0, dragStartY = 0;

  var happyUntil = 0;
  var squashVel = 0;
  var squash = 0;
  var bubbleTimer = null;
  var noteIdx = Math.floor(Math.random() * CALM_NOTES.length);

  var nextBlinkAt = performance.now() + 2600 + Math.random() * 2500;
  var blinkPhase = 0; // 0 = open, >0 = blinking timer
  var doubleBlinkPending = false;
  var nextWanderAt = performance.now() + 4500 + Math.random() * 4000;
  var nextZzzAt = 0;

  function showBubble(text) {
    bubble.textContent = text;
    bubble.classList.add("egcb-show");
    if (bubbleTimer) clearTimeout(bubbleTimer);
    bubbleTimer = setTimeout(function () {
      bubble.classList.remove("egcb-show");
    }, 2600);
  }

  function spawnSparks() {
    var glyphs = ["✦", "✧", "♥", "·"];
    var colors = ["#fff5b8", "#ffd1dc", "#c7f0ff", "#ffffff"];
    for (var i = 0; i < 4; i++) {
      var sp = document.createElement("span");
      sp.className = "egcb-spark";
      sp.textContent = glyphs[Math.floor(Math.random() * glyphs.length)];
      sp.style.color = colors[i % colors.length];
      sp.style.setProperty("--dx", Math.round((Math.random() - 0.5) * 62) + "px");
      sp.style.setProperty("--dy", Math.round(-26 - Math.random() * 28) + "px");
      actor.appendChild(sp);
      (function (el) {
        setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 980);
      })(sp);
    }
  }

  function spawnZzz() {
    var z = document.createElement("span");
    z.className = "egcb-zzz";
    z.textContent = Math.random() < 0.5 ? "z" : "Z";
    actor.appendChild(z);
    setTimeout(function () { if (z.parentNode) z.parentNode.removeChild(z); }, 2450);
  }

  function triggerHappy(quiet) {
    happyUntil = performance.now() + 1450;
    squashVel = 0.24;
    spawnSparks();
    if (!quiet) {
      showBubble(CALM_NOTES[noteIdx % CALM_NOTES.length]);
      noteIdx++;
    }
  }

  window.addEventListener("resize", function () {
    vw = window.innerWidth || 1280;
    vh = window.innerHeight || 800;
    var c = clampPos(x, y);
    x = c.x; y = c.y;
    var tc = clampPos(tx, ty);
    tx = tc.x; ty = tc.y;
  }, { passive: true });

  window.addEventListener("pointermove", function (ev) {
    mouseX = ev.clientX;
    mouseY = ev.clientY;
    lastMouseMove = performance.now();
    if (isDragging) {
      var c = clampPos(ev.clientX - dragOffsetX, ev.clientY - dragOffsetY);
      vx = (c.x - x) * 0.45;
      vy = (c.y - y) * 0.45;
      x = c.x;
      y = c.y;
      tx = x;
      ty = y;
      if (Math.hypot(ev.clientX - dragStartX, ev.clientY - dragStartY) > 6) {
        dragMoved = true;
      }
    }
  }, { passive: true });

  actor.addEventListener("pointerenter", function () {
    isHover = true;
    squashVel = Math.max(squashVel, 0.08);
  });
  actor.addEventListener("pointerleave", function () {
    isHover = false;
  });

  actor.addEventListener("pointerdown", function (ev) {
    if (ev.button !== 0 || ev.target === tuckBtn) return;
    isDragging = true;
    dragMoved = false;
    dragStartX = ev.clientX;
    dragStartY = ev.clientY;
    dragOffsetX = ev.clientX - x;
    dragOffsetY = ev.clientY - y;
    actor.classList.add("egcb-dragging");
    try { actor.setPointerCapture(ev.pointerId); } catch (_) {}
    squashVel = -0.14;
  });

  function endDrag(ev) {
    if (!isDragging) return;
    isDragging = false;
    actor.classList.remove("egcb-dragging");
    try { if (ev && ev.pointerId !== undefined) actor.releasePointerCapture(ev.pointerId); } catch (_) {}
    if (!dragMoved) {
      triggerHappy(false);
    } else {
      squashVel = 0.16;
      tx = x;
      ty = y;
      nextWanderAt = performance.now() + 9000 + Math.random() * 6000;
      saveState({ x: Math.round(x), y: Math.round(y) });
    }
  }
  actor.addEventListener("pointerup", endDrag);
  actor.addEventListener("pointercancel", endDrag);

  var lastFrame = performance.now();
  function tick(now) {
    var dt = Math.min(0.05, Math.max(0.001, (now - lastFrame) / 1000));
    lastFrame = now;

    if (!tucked) {
      var idleSec = (now - lastMouseMove) / 1000;
      var sleeping = !isDragging && !isHover && now > happyUntil && idleSec > 40;
      var happy = now < happyUntil;

      // Gentle autonomous drift between cozy margin spots
      if (!reducedMotion && !isDragging && !sleeping && now > nextWanderAt) {
        var wp = pickWaypoint();
        tx = wp.x;
        ty = wp.y;
        nextWanderAt = now + 9000 + Math.random() * 7500;
      }

      if (!isDragging) {
        var dx = tx - x;
        var dy = ty - y;
        var dist = Math.hypot(dx, dy);
        if (dist > 1.5 && !reducedMotion) {
          var maxSpeed = sleeping ? 18 : 68;
          var desiredVx = (dx / dist) * Math.min(maxSpeed, dist * 1.4);
          var desiredVy = (dy / dist) * Math.min(maxSpeed, dist * 1.4);
          vx += (desiredVx - vx) * Math.min(1, dt * 3.2);
          vy += (desiredVy - vy) * Math.min(1, dt * 3.2);
          x += vx * dt;
          y += vy * dt;
        } else {
          vx *= Math.pow(0.08, dt);
          vy *= Math.pow(0.08, dt);
        }
      }

      // Soft spring for jelly squish-bounce
      squashVel += (-squash * 38 - squashVel * 7.5) * dt;
      squash += squashVel;
      squash = Math.max(-0.22, Math.min(0.24, squash));

      // Gentle vertical bobbing wave
      var bobSpeed = sleeping ? 1.35 : 2.35;
      var bobAmp = reducedMotion ? 0 : (sleeping ? 2.8 : 5.2);
      var bob = Math.sin(now * 0.001 * bobSpeed) * bobAmp;

      // Subtle tilt into horizontal velocity (or curious hover tilt)
      var tilt = Math.max(-9, Math.min(9, vx * 0.11 + (isHover && !isDragging ? -3.5 : 0)));
      var sx = 1 + squash * 0.85;
      var sy = 1 - squash * 0.72;

      actor.style.transform = "translate3d(" + x.toFixed(1) + "px," + (y + bob).toFixed(1) + "px,0)";
      svg.style.transform = "rotate(" + tilt.toFixed(2) + "deg) scale(" + sx.toFixed(3) + "," + sy.toFixed(3) + ")";

      var shadowScale = Math.max(0.7, 1 - bob * 0.028);
      shadow.style.transform = "scaleX(" + shadowScale.toFixed(3) + ")";
      shadow.style.opacity = isDragging ? "0.25" : (0.55 + (1 - shadowScale) * 0.4).toFixed(2);

      // Eye tracking toward mouse cursor
      var cx = x + W * 0.5;
      var cy = y + H * 0.46;
      var mdx = mouseX - cx;
      var mdy = mouseY - cy;
      var mdist = Math.hypot(mdx, mdy) || 1;
      var maxLook = sleeping ? 0 : 5.4;
      var targetFaceX = (mdx / mdist) * Math.min(maxLook, mdist * 0.035);
      var targetFaceY = (mdy / mdist) * Math.min(maxLook * 0.78, mdist * 0.03);
      faceX += (targetFaceX - faceX) * Math.min(1, dt * 8.5);
      faceY += (targetFaceY - faceY) * Math.min(1, dt * 8.5);
      faceEl.setAttribute("transform", "translate(" + faceX.toFixed(2) + " " + faceY.toFixed(2) + ")");

      // Blink cadence
      if (!sleeping && !happy && now >= nextBlinkAt) {
        blinkPhase = 0.14;
        if (!doubleBlinkPending && Math.random() < 0.22) {
          doubleBlinkPending = true;
          nextBlinkAt = now + 240;
        } else {
          doubleBlinkPending = false;
          nextBlinkAt = now + 2600 + Math.random() * 3800;
        }
      }
      var eyeScaleY = 1;
      if (blinkPhase > 0) {
        blinkPhase = Math.max(0, blinkPhase - dt);
        var p = blinkPhase / 0.14;
        eyeScaleY = Math.max(0.08, Math.abs(p * 2 - 1));
      } else if (isDragging) {
        eyeScaleY = 1.12;
      }
      eyeL.setAttribute("transform", "translate(46 55) scale(1 " + eyeScaleY.toFixed(3) + ")");
      eyeR.setAttribute("transform", "translate(65 54.5) scale(1 " + eyeScaleY.toFixed(3) + ")");

      // Expression state swap
      eyesOpenEl.setAttribute("opacity", (!happy && !sleeping) ? "1" : "0");
      eyesHappyEl.setAttribute("opacity", happy ? "1" : "0");
      eyesSleepEl.setAttribute("opacity", sleeping ? "1" : "0");

      var blush = happy ? "0.78" : (isHover || isDragging ? "0.48" : (sleeping ? "0.35" : "0.2"));
      cheekL.setAttribute("opacity", blush);
      cheekR.setAttribute("opacity", blush);

      // Gentle Zzz particles while napping
      if (sleeping && now >= nextZzzAt) {
        spawnZzz();
        nextZzzAt = now + 2200 + Math.random() * 1400;
      }
    }

    window.requestAnimationFrame(tick);
  }

  window.requestAnimationFrame(tick);
})();
"""
