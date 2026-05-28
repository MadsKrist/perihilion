class VideoTimeline {
  constructor({ outer, video, duration, mediaId }) {
    this.outer = outer;       // scrollable container
    this.video = video;
    this.duration = duration;
    this.mediaId = mediaId;

    this.INTERVAL = 2;        // seconds per thumbnail (filled in from API)
    this.THUMB_H = 102;
    this.TARGET_SECONDS = 45; // seconds visible in the viewport at once
    this.scale = this.outer.clientWidth / this.TARGET_SECONDS;
    this.THUMB_W = this.scale * this.INTERVAL;
    this.totalW = Math.max(this.outer.clientWidth, Math.ceil(duration * this.scale));

    this.inTime = 0;
    this.outTime = duration;

    this._build();
    this._bindEvents();
    this._bindKeys();
    this._loadThumbnails();
  }

  // ── DOM construction ──────────────────────────────────────────

  _build() {
    this.outer.innerHTML = '';

    // Inner positioned canvas
    this.inner = this._el('div', 'tl-inner');
    this.inner.style.width = this.totalW + 'px';
    this.outer.appendChild(this.inner);

    // Ruler
    this.ruler = this._el('div', 'tl-ruler');
    this.inner.appendChild(this.ruler);
    this._buildRuler();

    // Thumbnail strip
    this.strip = this._el('div', 'tl-strip');
    this.inner.appendChild(this.strip);

    // Outside-selection shading (left + right)
    this.shadeL = this._el('div', 'tl-shade tl-shade--left');
    this.shadeR = this._el('div', 'tl-shade tl-shade--right');
    this.strip.appendChild(this.shadeL);
    this.strip.appendChild(this.shadeR);

    // Selection border
    this.selection = this._el('div', 'tl-selection');
    this.strip.appendChild(this.selection);

    // Handles
    this.inHandle = this._el('div', 'tl-handle tl-handle--in');
    this.outHandle = this._el('div', 'tl-handle tl-handle--out');
    this.inner.appendChild(this.inHandle);
    this.inner.appendChild(this.outHandle);

    // Playhead (on top of everything)
    this.playhead = this._el('div', 'tl-playhead');
    this.inner.appendChild(this.playhead);

    this._updateAll();
  }

  _buildRuler() {
    const step = this.duration > 120 ? 30
               : this.duration > 60  ? 10
               : this.duration > 20  ? 5
               : 1;
    for (let t = 0; t <= this.duration + 0.01; t += step) {
      const tick = this._el('div', 'tl-tick');
      tick.style.left = (t * this.scale) + 'px';
      tick.textContent = _fmtRuler(t);
      this.ruler.appendChild(tick);
    }
  }

  // ── Thumbnail loading ─────────────────────────────────────────

  _loadThumbnails() {
    fetch(`/media/${this.mediaId}/thumbnails`)
      .then(r => r.json())
      .then(data => {
        this.INTERVAL = data.interval;
        this.scale = this.outer.clientWidth / this.TARGET_SECONDS;
        this.THUMB_W = this.scale * this.INTERVAL;
        this.totalW = Math.max(this.outer.clientWidth, Math.ceil(this.duration * this.scale));
        this.inner.style.width = this.totalW + 'px';
        // Rebuild ruler with correct scale
        this.ruler.innerHTML = '';
        this._buildRuler();

        data.thumbnails.forEach(({ index, time }) => {
          const img = this._el('img', 'tl-thumb');
          img.src = `/media/${this.mediaId}/thumbnail/${index}`;
          img.style.left = (time * this.scale) + 'px';
          img.style.width = this.THUMB_W + 'px';
          img.loading = 'lazy';
          img.draggable = false;
          this.strip.appendChild(img);
        });
        this._updateAll();
      });
  }

  // ── Event binding ─────────────────────────────────────────────

  _bindEvents() {
    // Sync playhead with video
    this.video.addEventListener('timeupdate', () => {
      this._movePlayhead(this.video.currentTime);
    });

    // Left-click: set in-point and snap out-point to +15 s
    this.strip.addEventListener('click', e => {
      if (e.target === this.inHandle || e.target === this.outHandle) return;
      const x = this._stripX(e);
      const t = _clamp(x / this.scale, 0, this.duration);
      this.video.currentTime = t;
      this.inTime  = t;
      this.outTime = _clamp(t + 15, t + 0.1, this.duration);
      this._updateAll();
      _syncTrimInputs(this.inTime, this.outTime);
    });

    // Right-click: set out-point
    this.strip.addEventListener('contextmenu', e => {
      e.preventDefault();
      if (e.target === this.inHandle || e.target === this.outHandle) return;
      const x = this._stripX(e);
      const t = _clamp(x / this.scale, 0, this.duration);
      this.outTime = _clamp(t, this.inTime + 0.1, this.duration);
      this._updateAll();
      _syncTrimInputs(this.inTime, this.outTime);
    });

    // Drag in-handle
    this._makeDraggable(this.inHandle, x => {
      this.inTime = _clamp(x / this.scale, 0, this.duration);
      this.outTime = _clamp(this.inTime + 15, this.inTime + 0.1, this.duration);
      this._updateAll();
      _syncTrimInputs(this.inTime, this.outTime);
    });

    // Drag out-handle
    this._makeDraggable(this.outHandle, x => {
      this.outTime = _clamp(x / this.scale, this.inTime + 0.1, this.duration);
      this._updateAll();
      _syncTrimInputs(this.inTime, this.outTime);
    });
  }

  _makeDraggable(el, onX) {
    let active = false;

    const start = e => { active = true; e.preventDefault(); };
    const move  = e => {
      if (!active) return;
      const clientX = e.touches ? e.touches[0].clientX : e.clientX;
      onX(this._stripXFromClient(clientX));
    };
    const end   = () => { active = false; };

    el.addEventListener('mousedown', start);
    el.addEventListener('touchstart', start, { passive: false });
    document.addEventListener('mousemove', move);
    document.addEventListener('touchmove', move, { passive: false });
    document.addEventListener('mouseup', end);
    document.addEventListener('touchend', end);
  }

  _bindKeys() {
    document.addEventListener('keydown', e => {
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;

      if (e.code === 'Space') {
        e.preventDefault();
        const iconPlay  = document.getElementById('icon-play');
        const iconPause = document.getElementById('icon-pause');
        if (this.video.paused) {
          this.video.play();
          if (iconPlay)  iconPlay.style.display  = 'none';
          if (iconPause) iconPause.style.display = '';
        } else {
          this.video.pause();
          if (iconPlay)  iconPlay.style.display  = '';
          if (iconPause) iconPause.style.display = 'none';
        }

      } else if (e.code === 'ArrowLeft') {
        e.preventDefault();
        this.video.currentTime = _clamp(this.video.currentTime - 5, 0, this.duration);

      } else if (e.code === 'ArrowRight') {
        e.preventDefault();
        this.video.currentTime = _clamp(this.video.currentTime + 5, 0, this.duration);

      } else if (e.code === 'Enter' && e.ctrlKey) {
        e.preventDefault();
        this.inTime = _clamp(this.video.currentTime, 0, this.duration);
        this.outTime = _clamp(this.inTime + 15, this.inTime + 0.1, this.duration);
        this._updateAll();
        _syncTrimInputs(this.inTime, this.outTime);
      }
    });

    this.outer.addEventListener('wheel', e => {
      if (e.deltaY !== 0) {
        e.preventDefault();
        this.outer.scrollLeft += e.deltaY;
      }
    }, { passive: false });
  }

  // ── Layout updates ────────────────────────────────────────────

  _updateAll() {
    const inX  = this.inTime  * this.scale;
    const outX = this.outTime * this.scale;

    this.inHandle.style.left  = inX  + 'px';
    this.outHandle.style.left = outX + 'px';

    this.selection.style.left  = inX + 'px';
    this.selection.style.width = (outX - inX) + 'px';

    this.shadeL.style.width = inX + 'px';
    this.shadeR.style.left  = outX + 'px';
    this.shadeR.style.width = (this.totalW - outX) + 'px';

    _syncTrimInputs(this.inTime, this.outTime);
  }

  _movePlayhead(t) {
    const x = t * this.scale;
    this.playhead.style.left = x + 'px';

    // Auto-scroll to keep playhead visible
    const margin = 80;
    const scrollL = this.outer.scrollLeft;
    const viewW   = this.outer.clientWidth;
    if (x < scrollL + margin) {
      this.outer.scrollLeft = Math.max(0, x - margin);
    } else if (x > scrollL + viewW - margin) {
      this.outer.scrollLeft = x - viewW + margin;
    }
  }

  // ── Coordinate helpers ────────────────────────────────────────

  _stripX(e) {
    return this._stripXFromClient(e.clientX);
  }

  _stripXFromClient(clientX) {
    const rect = this.strip.getBoundingClientRect();
    return clientX - rect.left;
  }

  // ── Utility ───────────────────────────────────────────────────

  _el(tag, cls) {
    const el = document.createElement(tag);
    el.className = cls;
    return el;
  }
}

// ── Helpers ────────────────────────────────────────────────────

function _clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function _fmtRuler(s) {
  const m = Math.floor(s / 60);
  const sec = Math.floor(s % 60);
  return m > 0 ? `${m}:${String(sec).padStart(2, '0')}` : `0:${String(sec).padStart(2, '0')}`;
}

function _fmtFull(s) {
  const m = Math.floor(s / 60);
  const sec = Math.floor(s % 60);
  const cs  = Math.floor((s % 1) * 100);
  return `${m}:${String(sec).padStart(2, '0')}.${String(cs).padStart(2, '0')}`;
}

function _syncTrimInputs(inTime, outTime) {
  const si = document.getElementById('trim-start');
  const se = document.getElementById('trim-end');
  const di = document.getElementById('in-display');
  const de = document.getElementById('out-display');
  if (si) si.value = inTime.toFixed(3);
  if (se) se.value = outTime.toFixed(3);
  if (di) di.textContent = _fmtRuler(inTime);
  if (de) de.textContent = _fmtRuler(outTime);
}

// ── Init ───────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  const video  = document.getElementById('source-video');
  const outer  = document.getElementById('timeline-outer');
  const playBtn = document.getElementById('play-btn');
  const iconPlay  = document.getElementById('icon-play');
  const iconPause = document.getElementById('icon-pause');
  const currentTimeEl = document.getElementById('current-time');

  if (!video) return;

  // Play/pause
  if (playBtn) {
    playBtn.addEventListener('click', () => {
      if (video.paused) {
        video.play();
        iconPlay.style.display  = 'none';
        iconPause.style.display = '';
      } else {
        video.pause();
        iconPlay.style.display  = '';
        iconPause.style.display = 'none';
      }
    });
    video.addEventListener('ended', () => {
      iconPlay.style.display  = '';
      iconPause.style.display = 'none';
    });
  }

  // Current-time display
  if (currentTimeEl) {
    video.addEventListener('timeupdate', () => {
      currentTimeEl.textContent = _fmtFull(video.currentTime);
    });
  }

  // Build timeline once metadata is known
  if (outer) {
    const initTimeline = () => {
      const duration = video.duration;
      const mediaId  = outer.dataset.mediaId;
      if (!duration || !mediaId) return;
      new VideoTimeline({ outer, video, duration, mediaId: Number(mediaId) });
    };

    if (video.readyState >= 1) {
      initTimeline();
    } else {
      video.addEventListener('loadedmetadata', initTimeline, { once: true });
    }
  }
});
