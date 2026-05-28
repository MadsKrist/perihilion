// ── Sidebar ────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', function () {
  const sidebar = document.getElementById('sidebar');
  const toggleBtn = document.getElementById('sidebar-toggle');
  if (!sidebar || !toggleBtn) return;

  if (localStorage.getItem('sb-collapsed') === '1') {
    document.body.classList.add('sidebar-collapsed');
  }

  toggleBtn.addEventListener('click', () => {
    const collapsed = document.body.classList.toggle('sidebar-collapsed');
    localStorage.setItem('sb-collapsed', collapsed ? '1' : '0');
  });

  const here = location.pathname + location.search;
  sidebar.querySelectorAll('.sidebar-item').forEach(el => {
    if (el.dataset.match === here) el.classList.add('active');
  });
});

// Upload page: drag-and-drop + preview
const dropZone = document.getElementById('drop-zone');
const fileInput = document.getElementById('file-input');
const submitBtn = document.getElementById('submit-btn');
const filePreview = document.getElementById('file-preview');
const form = document.getElementById('upload-form');

if (dropZone) {
  dropZone.addEventListener('click', () => fileInput.click());

  dropZone.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropZone.classList.add('dragover');
  });

  dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragover'));

  dropZone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropZone.classList.remove('dragover');
    const dropped = e.dataTransfer.files;
    if (!dropped.length) return;
    const dt = new DataTransfer();
    for (const f of dropped) dt.items.add(f);
    fileInput.files = dt.files;
    showFiles(fileInput.files);
  });

  fileInput.addEventListener('change', () => {
    if (fileInput.files.length) showFiles(fileInput.files);
  });

  function showFiles(fileList) {
    submitBtn.disabled = false;
    filePreview.classList.remove('hidden');
    filePreview.innerHTML = '';

    if (fileList.length === 1) {
      const file = fileList[0];
      const url = URL.createObjectURL(file);
      if (file.type.startsWith('image/')) {
        const img = document.createElement('img');
        img.src = url;
        filePreview.appendChild(img);
      } else if (file.type.startsWith('video/')) {
        const vid = document.createElement('video');
        vid.src = url;
        vid.controls = true;
        vid.muted = true;
        filePreview.appendChild(vid);
      }
      dropZone.querySelector('p').textContent = fileList[0].name;
    } else {
      const ul = document.createElement('ul');
      ul.className = 'file-list';
      for (const f of fileList) {
        const li = document.createElement('li');
        li.textContent = f.name;
        ul.appendChild(li);
      }
      filePreview.appendChild(ul);
      dropZone.querySelector('p').textContent = `${fileList.length} files selected`;
    }
  }

  // JS-driven parallel upload — one XHR per file, up to 3 at once
  if (form) {
    form.addEventListener('submit', async (e) => {
      e.preventDefault();

      const allFiles = Array.from(fileInput.files);
      if (!allFiles.length) return;

      // Split .txt sidecars from media files and build stem→caption map
      const captions = {};
      const mediaFiles = [];
      for (const f of allFiles) {
        if (f.name.toLowerCase().endsWith('.txt')) {
          captions[f.name.slice(0, -4)] = (await f.text()).trim();
        } else {
          mediaFiles.push(f);
        }
      }
      if (!mediaFiles.length) return;

      // Hide selection UI, reveal upload-progress UI
      dropZone.classList.add('hidden');
      filePreview.classList.add('hidden');
      submitBtn.classList.add('hidden');

      const overallWrap = document.getElementById('upload-overall');
      const overallFill = document.getElementById('overall-fill');
      const summaryEl  = document.getElementById('upload-summary');
      const fileRows   = document.getElementById('file-rows');
      const doneActions = document.getElementById('upload-done-actions');

      overallWrap.classList.remove('hidden');
      fileRows.classList.remove('hidden');
      fileRows.innerHTML = '';

      const total      = mediaFiles.length;
      let   completed  = 0;
      const totalBytes = mediaFiles.reduce((s, f) => s + f.size, 0);
      const bytesSent  = new Map(mediaFiles.map(f => [f, 0]));

      function updateOverall() {
        const sent = [...bytesSent.values()].reduce((s, v) => s + v, 0);
        const pct  = totalBytes > 0 ? Math.round((sent / totalBytes) * 100) : 0;
        overallFill.style.width = pct + '%';
        summaryEl.textContent   = `${completed} / ${total} files · ${pct}%`;
      }
      updateOverall();

      // Build a progress row for each file
      const rowMap = new Map();
      for (const file of mediaFiles) {
        const row = document.createElement('div');
        row.className = 'file-upload-row';
        row.innerHTML = `
          <span class="file-upload-name" title="${file.name}">${file.name}</span>
          <div class="progress-bar" style="margin:0"><div class="progress-fill" style="width:0%;transition:width 0.1s linear"></div></div>
          <span class="file-upload-status">Waiting…</span>
        `;
        fileRows.appendChild(row);
        rowMap.set(file, row);
      }

      const results = { ok: [], duplicate: [], error: [] };

      function uploadFile(file) {
        return new Promise((resolve) => {
          const row    = rowMap.get(file);
          const fill   = row.querySelector('.progress-fill');
          const status = row.querySelector('.file-upload-status');
          const stem   = file.name.replace(/\.[^.]+$/, '');
          const caption = captions[stem] || '';

          const fd = new FormData();
          fd.append('file', file);
          if (caption) fd.append('caption', caption);

          const xhr = new XMLHttpRequest();
          status.textContent = 'Uploading…';

          xhr.upload.addEventListener('progress', (ev) => {
            if (!ev.lengthComputable) return;
            const pct = Math.round((ev.loaded / ev.total) * 100);
            fill.style.width = pct + '%';
            status.textContent = pct < 100 ? `${pct}%` : 'Processing…';
            bytesSent.set(file, ev.loaded);
            updateOverall();
          });

          // Fires when all bytes have left the browser
          xhr.upload.addEventListener('load', () => {
            fill.style.width = '100%';
            status.textContent = 'Processing…';
            bytesSent.set(file, file.size);
            updateOverall();
          });

          // Fires when the server response arrives
          xhr.addEventListener('load', () => {
            completed++;
            try {
              const res = JSON.parse(xhr.responseText);
              if (res.status === 'ok') {
                status.textContent = '✓ Done';
                row.classList.add('file-upload-row--ok');
                results.ok.push(res);
              } else if (res.status === 'duplicate') {
                status.textContent = '⚠ Duplicate';
                row.classList.add('file-upload-row--warn');
                results.duplicate.push(res);
              } else {
                status.textContent = `✗ ${res.reason || 'Error'}`;
                row.classList.add('file-upload-row--error');
                results.error.push(res);
              }
            } catch {
              status.textContent = '✗ Error';
              row.classList.add('file-upload-row--error');
              results.error.push({ filename: file.name, reason: 'Unexpected error' });
            }
            updateOverall();
            resolve();
          });

          xhr.addEventListener('error', () => {
            completed++;
            status.textContent = '✗ Network error';
            row.classList.add('file-upload-row--error');
            results.error.push({ filename: file.name, reason: 'Network error' });
            updateOverall();
            resolve();
          });

          xhr.open('POST', '/upload/single');
          xhr.send(fd);
        });
      }

      // Concurrency pool: drain the queue with up to 3 simultaneous uploads
      const CONCURRENCY = 3;
      const queue = [...mediaFiles];
      async function worker() {
        while (queue.length > 0) {
          const file = queue.shift();
          if (file) await uploadFile(file);
        }
      }
      await Promise.all(
        Array.from({ length: Math.min(CONCURRENCY, mediaFiles.length) }, worker)
      );

      // Force overall bar to 100% now that everything is resolved
      overallFill.style.width = '100%';
      const nOk = results.ok.length + results.duplicate.length;
      summaryEl.textContent = `${nOk} / ${total} files · Done`;

      if (results.error.length === 0 && results.duplicate.length === 0) {
        // All clean — redirect after a short pause so the user sees the ✓s
        await new Promise(r => setTimeout(r, 400));
        if (results.ok.length === 1) {
          window.location.href = `/media/${results.ok[0].id}`;
        } else {
          window.location.href = '/';
        }
      } else {
        // Some issues — stay on the page and offer a gallery link
        doneActions.classList.remove('hidden');
      }
    });
  }
}

// Export notifications
function showToast(message, type) {
  const container = document.getElementById('toast-container');
  if (!container) return;
  const el = document.createElement('div');
  el.className = 'toast' + (type ? ' toast--' + type : '');
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.classList.add('toast--out');
    el.addEventListener('animationend', () => el.remove(), { once: true });
  }, 3000);
}

const EXPORT_PATH = /\/media\/\d+\/(trim|clip15|resize|crop|extract_frames)/;

document.addEventListener('htmx:beforeRequest', (e) => {
  if (EXPORT_PATH.test(e.detail.requestConfig?.path ?? '')) {
    showToast('Exporting clip…');
  }
});

document.addEventListener('htmx:afterRequest', (e) => {
  if (!EXPORT_PATH.test(e.detail.requestConfig?.path ?? '')) return;
  if (e.detail.successful) {
    showToast('Export complete!', 'success');
  } else {
    showToast('Export failed.', 'error');
  }
});

// Video detail: seek on hover in gallery cards
document.querySelectorAll('.card-thumb--video video').forEach((vid) => {
  const thumb = vid.parentElement;
  thumb.addEventListener('mousemove', (e) => {
    const rect = thumb.getBoundingClientRect();
    const ratio = (e.clientX - rect.left) / rect.width;
    if (vid.duration) vid.currentTime = ratio * vid.duration;
  });
});
