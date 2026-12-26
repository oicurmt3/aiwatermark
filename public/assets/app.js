/* Unmark — browser logic. No framework, no build step, no third-party code.
   Everything shown from an API response is inserted with textContent (never
   innerHTML), so filenames and report strings can't inject markup. */
(() => {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const MAX_PREVIEW = 20000;
  // Relative so the same UI works at the local gateway's root (http://127.0.0.1:8770/)
  // and in the cPanel subfolder (https://sandgroper.net/aiwatermark/).
  const API_BASE = 'api/';

  // ----------------------------------------------------------- tiny helpers

  function icon(name, className = 'icon') {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', className);
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    const use = document.createElementNS(SVG_NS, 'use');
    use.setAttribute('href', '#i-' + name);
    svg.appendChild(use);
    return svg;
  }

  function appendChildren(node, children) {
    for (const child of children) {
      if (child === null || child === undefined || child === false || child === '') continue;
      if (Array.isArray(child)) appendChildren(node, child);
      else if (child instanceof Node) node.appendChild(child);
      else node.appendChild(document.createTextNode(String(child)));
    }
  }

  function h(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === 'class') node.className = value;
        else if (key === 'dataset') Object.assign(node.dataset, value);
        else if (key === 'text') node.textContent = String(value);
        else if (value === true) node.setAttribute(key, '');
        else node.setAttribute(key, String(value));
      }
    }
    appendChildren(node, children);
    return node;
  }

  function plural(n, one, many) {
    const num = Number(n) || 0;
    return `${num.toLocaleString()} ${num === 1 ? one : many}`;
  }

  function count(n, one, many) {
    return plural(n, one, many);
  }

  function joinList(items) {
    try {
      return new Intl.ListFormat('en', { style: 'long', type: 'conjunction' }).format(items);
    } catch {
      return items.join(', ');
    }
  }

  function formatBytes(n) {
    const num = Number(n) || 0;
    if (num < 1024) return `${num.toLocaleString()} bytes`;
    const units = ['KB', 'MB', 'GB', 'TB'];
    let value = num / 1024;
    let i = 0;
    while (value >= 1024 && i < units.length - 1) {
      value /= 1024;
      i += 1;
    }
    const digits = value >= 100 ? 0 : value >= 10 ? 1 : 2;
    return `${value.toFixed(digits)} ${units[i]}`;
  }

  function messageOf(err) {
    if (err && typeof err.message === 'string' && err.message) return err.message;
    return 'Something went wrong. Please try again.';
  }

  // ------------------------------------------------------------- DOM anchors

  const TOOL = document.getElementById('tool');
  const TABS = {
    file: document.getElementById('tab-file'),
    text: document.getElementById('tab-text'),
  };
  const PANELS = {
    file: document.getElementById('panel-file'),
    text: document.getElementById('panel-text'),
  };
  const ROOTS = {
    file: document.getElementById('file-flow'),
    text: document.getElementById('text-flow'),
  };
  const FILE_INPUT = document.getElementById('file-input');
  const ANNOUNCER = document.getElementById('sr-status');
  const INSTALL_SUMMARY = document.getElementById('install-summary');
  const VERSION_LINE = document.getElementById('version-line');

  const FORMAT_LABEL = {
    pdf: 'PDF',
    docx: 'Word document',
    xlsx: 'Excel workbook',
    pptx: 'PowerPoint deck',
    odt: 'OpenDocument text',
    epub: 'EPUB book',
    html: 'HTML page',
    htm: 'HTML page',
    markdown: 'Markdown',
    md: 'Markdown',
    mdx: 'MDX',
    tex: 'LaTeX document',
    ltx: 'LaTeX document',
    png: 'PNG image',
    jpeg: 'JPEG image',
    jpg: 'JPEG image',
    webp: 'WebP image',
    avif: 'AVIF image',
    heic: 'HEIC image',
    heif: 'HEIC image',
    bmp: 'BMP image',
    gif: 'GIF image',
    tiff: 'TIFF image',
    tif: 'TIFF image',
    svg: 'SVG vector',
    mp4: 'MP4 video',
    mov: 'QuickTime video',
    m4v: 'M4V video',
    m4a: 'M4A audio',
    wav: 'WAV audio',
    mp3: 'MP3 audio',
    flac: 'FLAC audio',
    ogg: 'OGG audio',
    opus: 'Opus audio',
    aac: 'AAC audio',
    txt: 'Plain text',
    text: 'Plain text',
  };

  const CONF_LABEL = {
    confirmed: 'Confirmed',
    probable: 'Probable',
    informational: 'Informational',
    likely_false_positive: 'Likely false positive',
  };

  // ------------------------------------------------------------------ state

  function freshFlow(mode) {
    const options = mode === 'text'
      ? { normalizeSpaces: true, aggressiveHomoglyphs: false, nfkc: false, layerB: false }
      : {
          keepNonAi: false,
          normalizeSpaces: true,
          alsoLayerText: true,
          aggressiveHomoglyphs: false,
          nfkc: false,
          layerB: false,
        };
    return {
      phase: 'idle', // idle | checking | inspected | cleaning | cleaned | failed (file only)
      file: null,
      input: '',
      base64: null,
      byteLength: 0,
      inspect: null,
      clean: null,
      cleanedBytes: null,
      cleanedText: '',
      error: '',
      token: 0,
      options,
    };
  }

  const state = {
    meta: null,
    metaError: '',
    metaToken: 0,
    mode: 'file',
    file: freshFlow('file'),
    text: freshFlow('text'),
  };

  let announceTimer = 0;

  function announce(message) {
    window.clearTimeout(announceTimer);
    ANNOUNCER.textContent = '';
    announceTimer = window.setTimeout(() => {
      ANNOUNCER.textContent = message;
    }, 40);
  }

  // ---------------------------------------------------------- API + encoding

  async function postJson(path, payload) {
    let response;
    try {
      response = await fetch(`${API_BASE}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
    } catch {
      throw new Error('Unmark’s server did not answer. Is it still running?');
    }
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (!response.ok || !data || data.ok !== true) {
      const msg = data && typeof data.error === 'string' && data.error
        ? data.error
        : `Something went wrong (HTTP ${response.status}).`;
      throw new Error(msg);
    }
    return data;
  }

  function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = String(reader.result || '');
        const comma = result.indexOf(',');
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = () => reject(new Error('Your browser could not read that file from disk.'));
      reader.readAsDataURL(file);
    });
  }

  function bytesToBase64(bytes) {
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  }

  function base64ToBytes(b64) {
    const binary = atob(b64);
    const bytes = new Uint8Array(binary.length);
    const chunk = 0x8000;
    for (let i = 0; i < binary.length; i += chunk) {
      const end = Math.min(i + chunk, binary.length);
      for (let j = i; j < end; j += 1) bytes[j] = binary.charCodeAt(j);
    }
    return bytes;
  }

  function cleanedName(name) {
    const dot = name.lastIndexOf('.');
    if (dot <= 0) return `${name}.cleaned`;
    return `${name.slice(0, dot)}.cleaned${name.slice(dot)}`;
  }

  // ------------------------------------------------------------- small views

  function buildWaitingForMeta() {
    if (state.metaError) {
      return h('div', { class: 'alert alert--error', role: 'alert' },
        icon('alert'),
        h('div', { class: 'alert__body' },
          h('p', {}, state.metaError),
          h('button', { type: 'button', class: 'btn-link', dataset: { action: 'retry-meta' } }, 'Try again'),
        ),
      );
    }
    return h('div', { class: 'working', role: 'status' },
      h('span', { class: 'spinner', 'aria-hidden': 'true' }),
      h('p', { class: 'working__title' }, 'Waking the cleaning engine…'),
      h('p', { class: 'working__sub' }, 'This should only take a moment.'),
    );
  }

  function buildDropzone() {
    const limit = formatBytes(state.meta.limits.maxInputBytes);
    return h('button', {
      type: 'button',
      class: 'dropzone',
      dataset: { action: 'browse', dropzone: '1' },
      'aria-describedby': 'dropzone-hint',
    },
      h('span', { class: 'dropzone__icon' }, icon('upload')),
      h('span', { class: 'dropzone__title' }, 'Drop a file here, or ', h('span', { class: 'dropzone__link' }, 'browse')),
      h('span', { class: 'dropzone__hint', id: 'dropzone-hint' }, 'Text, images, documents, audio and video · one file at a time'),
      h('span', { class: 'dropzone__formats' },
        state.meta.hosted
          ? `Up to ${limit} · uploaded to this server, not stored`
          : `Up to ${limit} · stays on this computer`),
    );
  }

  function iconFor(kind, report) {
    if (kind === 'image') return 'image';
    if (kind === 'av') return 'film';
    if (kind === 'text') return 'text';
    if (kind === 'container') {
      const fmt = String((report && report.format) || '').toLowerCase();
      if (['md', 'markdown', 'mdx', 'html', 'htm', 'tex', 'ltx'].includes(fmt)) return 'text';
      return 'file';
    }
    return 'file';
  }

  function describeKind(kind, report) {
    if (kind === 'text') return 'Plain text';
    if (kind === 'unknown') return 'Unrecognised format';
    const fmt = String((report && report.format) || '').toLowerCase();
    if (fmt && FORMAT_LABEL[fmt]) return FORMAT_LABEL[fmt];
    if (kind === 'image') return 'Image';
    if (kind === 'av') return 'Audio / video';
    if (kind === 'container') return 'Document';
    return '';
  }

  function textStatsLabel(input) {
    const chars = Array.from(input).length;
    const words = input.trim() ? input.trim().split(/\s+/u).length : 0;
    return `${chars.toLocaleString()} ${chars === 1 ? 'character' : 'characters'} · ${words.toLocaleString()} ${words === 1 ? 'word' : 'words'}`;
  }

  function sourceInfo(mode, flow) {
    if (mode === 'text') {
      return {
        iconName: 'text',
        name: 'Pasted text',
        meta: textStatsLabel(flow.input),
      };
    }
    const ins = flow.inspect;
    let meta = formatBytes(flow.file.size);
    if (ins) {
      const k = describeKind(ins.kind, ins.report);
      if (k) meta += ` · ${k}`;
    }
    return {
      iconName: ins ? iconFor(ins.kind, ins.report) : 'file',
      name: flow.file.name,
      meta,
    };
  }

  function buildSource(mode, flow) {
    const info = sourceInfo(mode, flow);
    let action = null;
    if (mode === 'file') {
      action = h('button', {
        type: 'button',
        class: 'btn btn--quiet btn--small',
        dataset: { action: 'browse' },
        'aria-label': 'Choose a different file',
      }, icon('refresh', 'icon icon--sm'), 'Change');
    } else if (flow.phase === 'inspected' || flow.phase === 'cleaned') {
      action = h('button', {
        type: 'button',
        class: 'btn btn--quiet btn--small',
        dataset: { action: 'edit-text' },
      }, icon('edit', 'icon icon--sm'), 'Edit text');
    }
    return h('div', { class: 'source' },
      h('span', { class: 'source__icon' }, icon(info.iconName)),
      h('span', { class: 'source__text' },
        h('span', { class: 'source__name' }, info.name),
        h('span', { class: 'source__meta' }, info.meta),
      ),
      action ? h('div', { class: 'source__actions' }, action) : null,
    );
  }

  function buildWorking(title, sub) {
    return h('div', { class: 'working', role: 'status' },
      h('span', { class: 'spinner', 'aria-hidden': 'true' }),
      h('p', { class: 'working__title' }, title),
      sub ? h('p', { class: 'working__sub' }, sub) : null,
      h('div', { class: 'progress', 'aria-hidden': 'true' }),
    );
  }

  function buildErrorAlert(message, action) {
    return h('div', { class: 'alert alert--error', role: 'alert' },
      icon('alert'),
      h('div', { class: 'alert__body' },
        h('p', {}, message),
        action
          ? h('button', { type: 'button', class: 'btn-link', dataset: { action } }, 'Try again')
          : null,
      ),
    );
  }

  function buildVerdict(summary) {
    return h('div', { class: `verdict verdict--${summary.tone}` },
      h('span', { class: 'verdict__icon' }, icon(summary.iconName)),
      h('div', { class: 'verdict__copy' },
        h('p', { class: 'kicker' }, summary.kicker),
        h('h2', { class: 'verdict__title', tabindex: '-1', dataset: { heading: 'result' } }, summary.title),
        h('p', { class: 'verdict__desc' }, summary.desc),
      ),
    );
  }

  // --------------------------------------------------------- interpretation

  function inspectSummary(data) {
    const classes = (data.suspicious && data.suspicious.classes) || {};
    const prov = classes.provenance || {};
    const pSignals = prov.signals || {};
    const layer = classes.layer_a_unicode || {};
    const lSignals = layer.signals || {};
    const wm = classes.watermark_detector || {};
    const styl = classes.stylometry || {};
    const foundBits = [];

    if (prov.present) {
      const before = foundBits.length;
      if (pSignals.has_c2pa) foundBits.push('C2PA content credentials');
      if (pSignals.has_ai_metadata) foundBits.push('AI generator metadata');
      if (foundBits.length === before) foundBits.push('provenance metadata');
    }
    if (layer.actionable) {
      foundBits.push(count(lSignals.actionable_total, 'actionable hidden Unicode character', 'actionable hidden Unicode characters'));
    }
    if (wm.present) foundBits.push('a statistical watermark signal');
    if (styl.present) foundBits.push('an AI-style writing signal (a weak heuristic)');

    const informational = Number(lSignals.informational_total || 0);
    const verdict = !!(data.suspicious && data.suspicious.verdict);

    if (verdict) {
      return {
        tone: 'found',
        iconName: 'alert',
        kicker: 'Check complete',
        title: 'Marks found',
        desc: `The check found ${joinList(foundBits.length ? foundBits : ['signals worth reviewing'])} in this file.`,
      };
    }
    if (informational > 0) {
      return {
        tone: 'clean',
        iconName: 'check',
        kicker: 'Check complete',
        title: 'No actionable marks found',
        desc: `Nothing that needs removing turned up. Cleaning can still tidy ${count(informational, 'informational character', 'informational characters')}, such as wide spaces.`,
      };
    }
    if (layer.present) {
      return {
        tone: 'clean',
        iconName: 'check',
        kicker: 'Check complete',
        title: 'No actionable marks found',
        desc: 'Only informational characters turned up. Cleaning will normalize spacing as usual.',
      };
    }
    return {
      tone: 'clean',
      iconName: 'check',
      kicker: 'Check complete',
      title: 'No known marks found',
      desc: 'Nothing in this file matched the marks Unmark knows how to look for. It cannot see statistical or pixel-level watermarks — see the limits below.',
    };
  }

  function buildEvidence(data) {
    const classes = (data.suspicious && data.suspicious.classes) || {};
    const rows = [];

    const prov = classes.provenance;
    if (prov && prov.present) {
      const s = prov.signals || {};
      const bits = [];
      if (s.has_c2pa) bits.push('C2PA content credentials');
      if (s.has_ai_metadata) bits.push('AI generator metadata');
      rows.push({
        name: 'Provenance metadata',
        detail: bits.length ? bits.join(' · ') : 'Embedded provenance markers were found.',
      });
    }

    const layer = classes.layer_a_unicode;
    if (layer && layer.present) {
      const s = layer.signals || {};
      const bits = [];
      if (Number(s.actionable_total) > 0) bits.push(count(s.actionable_total, 'actionable character', 'actionable characters'));
      if (Number(s.informational_total) > 0) bits.push(count(s.informational_total, 'informational character', 'informational characters'));
      rows.push({
        name: 'Hidden Unicode',
        detail: bits.length ? bits.join(' · ') : 'Unusual Unicode characters were found.',
      });
    }

    const wm = classes.watermark_detector;
    if (wm && wm.present) {
      const dets = Array.isArray(wm.signals && wm.signals.detectors) ? wm.signals.detectors : [];
      const names = dets
        .filter((d) => d && d.available && d.is_watermarked)
        .map((d) => d.detector)
        .filter(Boolean);
      rows.push({
        name: 'Statistical watermark',
        detail: names.length ? `Flagged by ${joinList(names)}.` : 'A configured detector flagged this content.',
      });
    }

    const styl = classes.stylometry;
    if (styl && styl.present) {
      const score = styl.signals ? styl.signals.score : null;
      const scoreText = typeof score === 'number' && Number.isFinite(score) ? ` (score ${score.toFixed(2)})` : '';
      rows.push({
        name: 'Writing-style signal',
        detail: `Heuristic AI-density score${scoreText}. A weak hint, not proof.`,
      });
    }

    if (!rows.length) return null;
    return h('ul', { class: 'evidence', 'aria-label': 'What the check found' },
      rows.map((r) => h('li', { class: 'evidence__item' },
        h('span', { class: 'evidence__dot', 'aria-hidden': 'true' }),
        h('div', {},
          h('span', { class: 'evidence__name' }, r.name),
          h('span', { class: 'evidence__detail' }, r.detail),
        ),
      )),
    );
  }

  function confClass(value) {
    if (value === 'confirmed' || value === 'probable' || value === 'informational') return value;
    if (value === 'likely_false_positive') return 'false-positive';
    return 'informational';
  }

  function buildTechnical(data) {
    const report = data.report || {};
    let rows = [];
    const notes = [];

    if (data.kind === 'text') {
      const hits = Array.isArray(report.hits) ? report.hits : [];
      rows = hits.map((hit) => ({
        conf: typeof hit.confidence === 'string' ? hit.confidence : '',
        text: `${hit.label || hit.codepoint || 'Unicode finding'} ×${Number(hit.count) || 1}`,
      }));
      const st = report.stylometry || {};
      if (Array.isArray(st.findings)) {
        const cs = Array.isArray(st.findings_confidence) ? st.findings_confidence : [];
        st.findings.forEach((text, i) => {
          if (typeof text === 'string' && text) rows.push({ conf: cs[i] || 'informational', text });
        });
      }
      if (Array.isArray(st.notes)) {
        for (const n of st.notes) if (typeof n === 'string' && n) notes.push(n);
      }
    } else {
      const fs = Array.isArray(report.findings) ? report.findings : [];
      const cs = Array.isArray(report.findings_confidence) ? report.findings_confidence : [];
      rows = fs.map((text, i) => ({
        conf: typeof cs[i] === 'string' ? cs[i] : '',
        text: String(text),
      }));
    }
    if (Array.isArray(report.notes)) {
      for (const n of report.notes) if (typeof n === 'string' && n) notes.push(n);
    }

    if (!rows.length && !notes.length) return null;

    const body = [];
    if (rows.length) {
      body.push(h('ul', { class: 'findings' },
        rows.map((r) => h('li', {},
          r.conf
            ? h('span', { class: `conf conf--${confClass(r.conf)}` }, CONF_LABEL[r.conf] || r.conf)
            : null,
          h('span', { class: 'finding__text' }, r.text),
        )),
      ));
    }
    if (notes.length) {
      body.push(h('details', { class: 'more' },
        h('summary', {},
          icon('info', 'icon icon--sm'),
          h('span', {}, 'Scanner notes'),
          icon('chevron', 'icon more__chevron'),
        ),
        h('div', { class: 'more__body' },
          h('ul', { class: 'notes-list' }, notes.map((n) => h('li', {}, n))),
        ),
      ));
    }

    return h('details', { class: 'more' },
      h('summary', {},
        icon('info', 'icon icon--sm'),
        h('span', {}, rows.length ? 'Technical findings' : 'Scanner notes'),
        rows.length ? h('span', { class: 'more__count' }, String(rows.length)) : null,
        icon('chevron', 'icon more__chevron'),
      ),
      h('div', { class: 'more__body' }, body),
    );
  }

  function optionDefs(kind) {
    const defs = [];
    if (kind === 'image' || kind === 'av') {
      defs.push({
        key: 'keepNonAi',
        title: 'Keep ordinary metadata',
        help: 'Camera details, author, dates and titles. Leave this off to remove all embedded metadata.',
      });
    }
    if (kind === 'container') {
      defs.push({
        key: 'keepNonAi',
        title: 'Keep ordinary document properties',
        help: 'Title, author, revision and similar info that isn’t an AI marker. Leave this off to remove all embedded metadata.',
      });
      defs.push({
        key: 'alsoLayerText',
        title: 'Clean hidden characters in the document text',
        help: 'Apply the invisible-Unicode clean to words, slides, cells and notes.',
      });
    }
    if (kind === 'text' || kind === 'container') {
      defs.push({
        key: 'normalizeSpaces',
        title: 'Normalize exotic spaces',
        help: 'Turn wide and other look-alike spaces into ordinary spaces.',
      });
    }
    if (kind === 'text') {
      defs.push({
        key: 'aggressiveHomoglyphs',
        title: 'Normalize look-alike letters',
        help: 'Swap confusable letters from other alphabets for Latin ones. This can visibly change names or symbols — review the result.',
      });
      defs.push({
        key: 'nfkc',
        title: 'Apply NFKC Unicode normalization',
        help: 'A deeper compatibility normalization. It can change formatting and some symbols.',
      });
      if (state.meta && state.meta.layer_b && state.meta.layer_b.available) {
        defs.push({
          key: 'layerB',
          title: 'Rewrite wording to weaken statistical watermarks (Layer B)',
          help: state.meta.layer_b.remote
            ? 'Uses the configured remote language model: your text leaves this computer.'
            : 'Uses the language model configured on this computer.',
        });
      }
    }
    return defs;
  }

  function buildOptions(flow, kind) {
    const defs = optionDefs(kind);
    const notes = [];

    const body = defs.map((d) => h('label', { class: 'option' },
      h('input', {
        type: 'checkbox',
        dataset: { option: d.key },
        checked: !!flow.options[d.key],
      }),
      h('span', {},
        h('span', { class: 'option__title' }, d.title),
        h('span', { class: 'option__help' }, d.help),
      ),
    ));

    if (kind === 'text' && state.meta && state.meta.layer_b && !state.meta.layer_b.available) {
      notes.push(h('p', { class: 'options-note' },
        icon('info'),
        h('span', {}, 'Statistical watermark rewriting (Layer B) isn’t set up on this install. Cleaning here is deterministic: hidden characters and spacing tricks only.'),
      ));
    }
    if (kind === 'av') {
      notes.push(h('p', { class: 'options-note' },
        icon('info'),
        h('span', {}, 'Destructive audio and per-frame video watermark removal are not run by this clean.'),
      ));
    }
    if (kind === 'image') {
      notes.push(h('p', { class: 'options-note' },
        icon('info'),
        h('span', {}, 'Pixel-level watermarks are not removed. This clean strips embedded metadata only.'),
      ));
    }

    return h('details', { class: 'more' },
      h('summary', {},
        icon('sliders', 'icon icon--sm'),
        h('span', {}, 'Cleaning options'),
        icon('chevron', 'icon more__chevron'),
      ),
      h('div', { class: 'more__body' }, body, notes.length ? notes : null),
    );
  }

  function buildInspectedActions(mode, flow) {
    const busy = flow.phase === 'cleaning';
    const kind = flow.inspect.kind;
    return h('div', { class: 'actions' },
      h('button', {
        type: 'button',
        class: 'btn btn--primary',
        dataset: { action: 'clean' },
        disabled: busy,
      },
        busy ? h('span', { class: 'btn-spinner', 'aria-hidden': 'true' }) : icon('spark'),
        busy ? 'Cleaning…' : (kind === 'text' ? 'Clean text' : 'Clean this file'),
      ),
      h('button', { type: 'button', class: 'btn btn--quiet', dataset: { action: 'reset' } },
        icon('refresh'), 'Start over'),
      h('p', { class: 'actions__note' }, 'You’ll get a new copy. Your original isn’t touched.'),
    );
  }

  function buildUnknown(data) {
    return h('div', { class: 'result' },
      buildVerdict({
        tone: 'neutral',
        iconName: 'info',
        kicker: 'Check complete',
        title: 'We can’t read this file type.',
        desc: 'Unmark didn’t recognise the format, so it won’t touch the file. Try a file with a familiar extension — plain text, an image, a PDF or Office document, EPUB, or audio/video.',
      }),
      h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'btn btn--primary', dataset: { action: 'reset' } },
          icon('refresh'), 'Choose another file'),
      ),
    );
  }

  function buildResult(mode, flow) {
    const data = flow.inspect;
    const kind = data.kind;
    const children = [
      buildVerdict(inspectSummary(data)),
      buildEvidence(data),
      buildTechnical(data),
      buildOptions(flow, kind),
      buildInspectedActions(mode, flow),
    ];
    if (flow.error) children.unshift(buildErrorAlert(flow.error));
    return h('div', {
      class: 'result',
      'aria-busy': flow.phase === 'cleaning' ? 'true' : null,
    }, children);
  }

  function buildInspected(mode, flow) {
    if (flow.inspect.kind === 'unknown') {
      const out = [];
      if (flow.error) out.push(buildErrorAlert(flow.error));
      out.push(buildUnknown(flow.inspect));
      return out;
    }
    return [buildResult(mode, flow)];
  }

  // ------------------------------------------------------------ clean result

  function changesFor(kind, report) {
    const changes = [];
    if (kind === 'text') {
      const stats = report.stats || {};
      for (const [label, n] of Object.entries(stats.removed || {})) {
        changes.push(`Removed ${Number(n) || 0} × ${label}`);
      }
      for (const [label, n] of Object.entries(stats.replaced || {})) {
        changes.push(`Normalized ${Number(n) || 0} × ${label}`);
      }
      if (stats.nfkc_changed) changes.push('Applied NFKC compatibility normalization');
      if (report.layer_b) changes.push('Rewrote the wording with the Layer B strategy');
    } else if (Array.isArray(report.actions)) {
      // Collapse repeated report lines (e.g. three identical PNG tEXt drops)
      // into one readable line instead of showing the same action three times.
      const counts = new Map();
      for (const action of report.actions) {
        if (typeof action === 'string' && action) counts.set(action, (counts.get(action) || 0) + 1);
      }
      for (const [action, n] of counts) changes.push(n > 1 ? `${action} ×${n}` : action);
    }
    return changes;
  }

  function scopeText(kind, flow) {
    if (kind === 'text') {
      if (flow.clean && flow.clean.report && flow.clean.report.layer_b) {
        return 'Layer B rewrote the wording to help weaken statistical watermarks. A rewrite is best-effort, not a guarantee that a detector will stop flagging the text.';
      }
      return 'Deterministic clean only: hidden characters and space look-alikes were removed. Statistical (token-sampling) watermarks were not tested or rewritten — that needs an optional Layer B model.';
    }
    if (kind === 'image') return 'Embedded metadata was cleaned. Pixel-level or visible watermarks are not changed by this clean.';
    if (kind === 'av') return 'Embedded container metadata was cleaned. The audio watermark chain and per-frame video purification are not run by this clean.';
    if (kind === 'container') return 'Metadata, embedded media tags and hidden characters in the document text were cleaned. Visible watermarks, or pixel-level marks inside images, stay as they are.';
    return '';
  }

  function buildResidualAlert(report) {
    const post = Array.isArray(report.post_findings)
      ? report.post_findings.filter((x) => typeof x === 'string' && x)
      : [];
    const residual = !!(report.still_has_c2pa || report.still_has_ai_metadata) || post.length > 0;
    if (!residual) return null;

    const lines = [];
    if (report.still_has_c2pa) lines.push('C2PA content credentials are still present.');
    if (report.still_has_ai_metadata) lines.push('AI-looking metadata is still present.');

    const body = h('div', { class: 'alert__body' },
      h('strong', { class: 'alert__title' }, 'Some marks may remain'),
    );
    if (lines.length) body.appendChild(h('p', {}, lines.join(' ')));
    if (post.length) {
      body.appendChild(h('p', {}, 'The post-clean scan still reports:'));
      body.appendChild(h('ul', {}, post.slice(0, 8).map((x) => h('li', {}, x))));
      if (post.length > 8) body.appendChild(h('p', {}, `…and ${post.length - 8} more.`));
    }
    body.appendChild(h('p', {}, 'The format may need an optional helper that isn’t installed, or the file may be unusually structured.'));
    return h('div', { class: 'alert alert--warn', role: 'status' }, icon('alert'), body);
  }

  function buildReceipt(before, after, changes, changed) {
    let delta;
    if (after === before) delta = changed ? 'same size' : 'no change';
    else if (after > before) delta = `+${formatBytes(after - before)}`;
    else delta = `${formatBytes(before - after)} smaller`;

    const list = changed && changes.length
      ? h('ul', { class: 'changes' }, changes.map((c) => h('li', {}, c)))
      : h('p', { class: 'nochange' }, 'Nothing in this file needed changing.');

    return h('div', { class: 'receipt' },
      h('div', { class: 'receipt__sizes' },
        h('div', { class: 'size' }, h('span', { class: 'kicker' }, 'Before'), h('span', { class: 'size__value' }, formatBytes(before))),
        icon('arrow-right', 'icon size__arrow'),
        h('div', { class: 'size' }, h('span', { class: 'kicker' }, 'After'), h('span', { class: 'size__value' }, formatBytes(after))),
        h('span', { class: 'size__delta' }, delta),
      ),
      h('div', { class: 'receipt__changes' },
        h('h3', {}, 'What changed'),
        list,
      ),
    );
  }

  function buildCleaned(mode, flow) {
    const data = flow.clean;
    const report = data.report || {};
    const kind = data.kind;
    const before = mode === 'text' ? (flow.byteLength || 0) : (flow.file ? flow.file.size : 0);
    const after = flow.cleanedBytes ? flow.cleanedBytes.length : 0;
    const changes = changesFor(kind, report);
    let changed;
    if (typeof report.changed === 'boolean') changed = report.changed;
    else changed = changes.length > 0;

    if (changed && !changes.length) changes.push('Removed embedded marks from this copy');

    let title;
    let desc;
    if (!changed) {
      title = 'Nothing needed changing.';
      desc = 'No marks that Unmark can remove were found in this file, so the copy is identical to the original.';
    } else {
      title = 'Your clean copy is ready.';
      if (kind === 'text') {
        const stats = report.stats || {};
        const bits = [];
        if (Number(stats.removed_count) > 0) bits.push(`removed ${count(stats.removed_count, 'hidden character', 'hidden characters')}`);
        if (Number(stats.replaced_count) > 0) bits.push(`normalized ${count(stats.replaced_count, 'exotic space', 'exotic spaces')}`);
        desc = bits.length
          ? `Unmark ${joinList(bits)}. The original is untouched.`
          : 'Unmark cleaned this text with the options you chose. The original is untouched.';
      } else {
        desc = 'Embedded marks were cleaned from this copy. Review what changed below, then download it. The original is untouched.';
      }
    }

    const out = [
      buildVerdict({
        tone: 'clean',
        iconName: 'check',
        kicker: 'Clean complete',
        title,
        desc,
      }),
    ];

    if (kind === 'text') {
      const text = flow.cleanedText || '';
      const truncated = text.length > MAX_PREVIEW;
      const preview = truncated ? text.slice(0, MAX_PREVIEW) : text;
      out.push(h('div', { class: 'preview' },
        h('div', { class: 'preview__head' },
          h('span', { class: 'preview__label' }, 'Cleaned text'),
          h('span', { class: 'preview__label' }, 'Preview'),
        ),
        h('pre', { class: 'cleaned-text', tabindex: '0', 'aria-label': 'Cleaned text preview' }, preview),
        truncated ? h('p', { class: 'preview__more' }, 'Preview shortened. Copy or download for the full text.') : null,
      ));
    }

    out.push(buildReceipt(before, after, changes, changed));

    const residual = kind === 'text' ? null : buildResidualAlert(report);
    if (residual) out.push(residual);

    out.push(h('p', { class: 'fineprint' }, icon('info'), h('p', {}, scopeText(kind, flow))));

    out.push(h('div', { class: 'actions' },
      h('button', { type: 'button', class: 'btn btn--primary', dataset: { action: 'download' } },
        icon('download'), kind === 'text' ? 'Download .txt' : 'Download cleaned file'),
      kind === 'text'
        ? h('button', { type: 'button', class: 'btn btn--ghost', dataset: { action: 'copy' } },
            icon('copy'), h('span', { dataset: { copyLabel: '1' } }, 'Copy text'))
        : null,
      h('button', { type: 'button', class: 'btn btn--quiet', dataset: { action: 'reset' } },
        icon('refresh'), mode === 'text' ? 'Clean more text' : 'Clean another file'),
    ));

    return out;
  }

  // --------------------------------------------------------------- rendering

  function buildFlow(mode, flow) {
    if (!state.meta) return [buildWaitingForMeta()];

    if (mode === 'file') {
      if (flow.phase === 'idle') return [buildDropzone()];
      const out = [buildSource('file', flow)];
      if (flow.phase === 'checking') {
        out.push(buildWorking('Checking for marks…',
          state.meta.hosted
            ? `${formatBytes(flow.file.size)} · uploaded to this server, not stored`
            : `${formatBytes(flow.file.size)} · this stays on your computer`));
      } else if (flow.phase === 'failed') {
        out.push(buildErrorAlert(flow.error || 'The check failed.', 'retry-file'));
        out.push(h('div', { class: 'actions' },
          h('button', { type: 'button', class: 'btn btn--ghost', dataset: { action: 'browse' } },
            icon('file'), 'Choose another file'),
        ));
      } else if (flow.phase === 'inspected' || flow.phase === 'cleaning') {
        out.push(...buildInspected('file', flow));
      } else if (flow.phase === 'cleaned') {
        out.push(...buildCleaned('file', flow));
      }
      return out;
    }

    // text flow
    if (flow.phase === 'idle') {
      const out = [buildTextForm(flow)];
      if (flow.error) out.push(buildErrorAlert(flow.error));
      return out;
    }
    const out = [buildSource('text', flow)];
    if (flow.phase === 'checking') {
      out.push(buildWorking('Checking for marks…', 'Pasted text'));
    } else if (flow.phase === 'inspected' || flow.phase === 'cleaning') {
      out.push(...buildInspected('text', flow));
    } else if (flow.phase === 'cleaned') {
      out.push(...buildCleaned('text', flow));
    }
    return out;
  }

  function renderFlow(mode) {
    ROOTS[mode].replaceChildren(...buildFlow(mode, state[mode]));
  }

  function renderBoth() {
    renderFlow('file');
    renderFlow('text');
  }

  function buildTextForm(flow) {
    return h('div', { class: 'text-form' },
      h('label', { class: 'text-form__label', for: 'text-input' },
        'Text to check',
        h('small', {}, state.meta.hosted ? 'Uploaded to this server, not stored' : 'Stays in this tab'),
      ),
      h('textarea', {
        class: 'textarea',
        id: 'text-input',
        rows: '8',
        placeholder: 'Paste the text you want to check…',
        spellcheck: 'false',
        autocomplete: 'off',
        autocapitalize: 'off',
        'aria-describedby': 'text-count',
      }, flow.input),
      h('div', { class: 'text-form__row' },
        h('p', { class: 'text-count', id: 'text-count' }, textStatsLabel(flow.input)),
        h('button', {
          type: 'button',
          class: 'btn btn--primary',
          id: 'text-check',
          dataset: { action: 'inspect-text' },
          disabled: !flow.input.trim(),
        }, icon('spark'), 'Check text'),
      ),
    );
  }

  function updateTextForm() {
    const flow = state.text;
    const counter = ROOTS.text.querySelector('#text-count');
    if (counter) counter.textContent = textStatsLabel(flow.input);
    const button = ROOTS.text.querySelector('#text-check');
    if (button) button.disabled = !flow.input.trim();
  }

  function setMode(mode, moveFocus = false) {
    if (mode !== 'file' && mode !== 'text') return;
    state.mode = mode;
    for (const m of ['file', 'text']) {
      const selected = m === mode;
      TABS[m].setAttribute('aria-selected', selected ? 'true' : 'false');
      TABS[m].tabIndex = selected ? 0 : -1;
      PANELS[m].hidden = !selected;
    }
    if (moveFocus) TABS[mode].focus();
  }

  function focusHeading(mode) {
    if (state.mode !== mode) return;
    requestAnimationFrame(() => {
      const heading = ROOTS[mode].querySelector('[data-heading]');
      if (heading) heading.focus();
    });
  }

  function focusDropzone() {
    requestAnimationFrame(() => {
      const dz = ROOTS.file.querySelector('.dropzone');
      if (dz) dz.focus();
    });
  }

  // ------------------------------------------------------------------ meta

  async function loadMeta() {
    const token = ++state.metaToken;
    state.metaError = '';
    applyMeta();
    renderBoth();
    try {
      let response;
      try {
        response = await fetch(`${API_BASE}meta`, { cache: 'no-store' });
      } catch {
        throw new Error('Unmark’s server is not responding. Is it still running?');
      }
      let data = null;
      try {
        data = await response.json();
      } catch {
        data = null;
      }
      if (!response.ok || !data || data.ok !== true) {
        throw new Error((data && data.error) || `The cleaning engine isn’t ready (HTTP ${response.status}).`);
      }
      if (token !== state.metaToken) return;
      state.meta = data;
      state.metaError = '';
      applyMeta();
      renderBoth();
    } catch (err) {
      if (token !== state.metaToken) return;
      state.meta = null;
      state.metaError = messageOf(err);
      applyMeta();
      renderBoth();
    }
  }

  function applyMeta() {
    if (!state.meta) {
      INSTALL_SUMMARY.textContent = state.metaError
        ? `Engine status unavailable — ${state.metaError}`
        : 'Checking what this install can do…';
      VERSION_LINE.textContent = 'Unmark web app';
      return;
    }
    const m = state.meta;
    const caps = m.capabilities || {};
    const tools = Object.entries(caps.tools || {});
    const found = tools.filter(([, v]) => v).map(([k]) => k);
    const missing = tools.filter(([, v]) => !v).map(([k]) => k);
    const rewrite = m.layer_b && m.layer_b.available
      ? (m.layer_b.remote ? 'Layer B rewrite configured (remote model)' : 'Layer B rewrite configured (local model)')
      : 'deterministic clean only — Layer B rewrite not configured';
    let helpers;
    if (!tools.length) helpers = 'no optional-helper report available';
    else if (!found.length) helpers = 'no optional helpers detected — some formats get a best-effort clean';
    else if (missing.length) helpers = `optional helpers found: ${found.join(', ')} (not found: ${missing.join(', ')})`;
    else helpers = `all optional helpers detected: ${found.join(', ')}`;
    INSTALL_SUMMARY.textContent = `This install — ${m.app.name} ${m.app.version} · watermarks-remover ${m.upstream.shortCommit ? 'main@' + m.upstream.shortCommit : m.upstream.version} · ${rewrite} · ${helpers}.`;
    VERSION_LINE.textContent = `${m.app.name} ${m.app.version} · engine ${m.upstream.name} ${m.upstream.shortCommit ? 'main@' + m.upstream.shortCommit : m.upstream.version} · ${m.upstream.license}`;
  }

  // ---------------------------------------------------------------- actions

  function resetFlow(mode) {
    state[mode].token += 1; // invalidate any response still in flight for the old flow
    state[mode] = freshFlow(mode);
    if (mode === 'file') FILE_INPUT.value = '';
    renderFlow(mode);
    if (mode === 'text') {
      requestAnimationFrame(() => {
        const ta = ROOTS.text.querySelector('#text-input');
        if (ta) ta.focus();
      });
      announce('Ready for new text.');
    } else {
      focusDropzone();
      announce('Ready for another file.');
    }
  }

  function editText() {
    const flow = state.text;
    flow.token += 1;
    flow.phase = 'idle';
    flow.inspect = null;
    flow.clean = null;
    flow.cleanedBytes = null;
    flow.cleanedText = '';
    flow.base64 = null;
    flow.error = '';
    renderFlow('text');
    requestAnimationFrame(() => {
      const ta = ROOTS.text.querySelector('#text-input');
      if (ta) {
        ta.focus();
        ta.setSelectionRange(ta.value.length, ta.value.length);
      }
    });
    announce('Editing the original text.');
  }

  function optionsFor(flow, kind) {
    const o = flow.options;
    if (kind === 'text') {
      const out = {
        layer_b: !!(state.meta.layer_b && state.meta.layer_b.available && o.layerB),
        normalize_spaces: !!o.normalizeSpaces,
        aggressive_homoglyphs: !!o.aggressiveHomoglyphs,
        nfkc: !!o.nfkc,
      };
      return out;
    }
    if (kind === 'container') {
      return {
        keep_non_ai_metadata: !!o.keepNonAi,
        strip_all_metadata: !o.keepNonAi,
        also_layer_a_text: !!o.alsoLayerText,
        normalize_spaces: !!o.normalizeSpaces,
        layer_b: false,
      };
    }
    if (kind === 'image' || kind === 'av') {
      return {
        keep_non_ai_metadata: !!o.keepNonAi,
        strip_all_metadata: !o.keepNonAi,
      };
    }
    return {};
  }

  async function inspectFile(file) {
    if (!file || !state.meta) return;
    const flow = state.file;
    const token = ++flow.token;
    flow.file = file;
    flow.base64 = null;
    flow.byteLength = file.size;
    flow.inspect = null;
    flow.clean = null;
    flow.cleanedBytes = null;
    flow.cleanedText = '';
    flow.error = '';
    flow.phase = 'checking';
    renderFlow('file');
    announce(`Checking ${file.name} for marks.`);

    try {
      if (file.size === 0) throw new Error('That file is empty. Pick a file with something in it.');
      if (file.size > state.meta.limits.maxInputBytes) {
        throw new Error(`That file is ${formatBytes(file.size)}. The limit is ${formatBytes(state.meta.limits.maxInputBytes)}.`);
      }
      const base64 = await fileToBase64(file);
      if (token !== flow.token) return;
      flow.base64 = base64;
      const data = await postJson('inspect', { file: base64, name: file.name });
      if (token !== flow.token) return;
      flow.inspect = data;
      flow.phase = 'inspected';
      flow.error = '';
      renderFlow('file');
      announceInspection(data);
      focusHeading('file');
    } catch (err) {
      if (token !== flow.token) return;
      flow.phase = 'failed';
      flow.error = messageOf(err);
      renderFlow('file');
      announce(`Could not check the file. ${flow.error}`);
    }
  }

  function announceInspection(data) {
    if (data.kind === 'unknown') {
      announce('Unrecognised file type. Unmark will not touch this file.');
      return;
    }
    const summary = inspectSummary(data);
    announce(`${summary.title}. ${summary.desc}`);
  }

  async function inspectText() {
    const flow = state.text;
    const text = flow.input;
    if (!text.trim()) {
      announce('Type or paste some text first.');
      return;
    }
    const token = ++flow.token;
    flow.phase = 'checking';
    flow.inspect = null;
    flow.clean = null;
    flow.cleanedBytes = null;
    flow.cleanedText = '';
    flow.error = '';
    renderFlow('text');
    announce('Checking the pasted text for marks.');

    try {
      const bytes = new TextEncoder().encode(text);
      flow.byteLength = bytes.length;
      flow.base64 = bytesToBase64(bytes);
      const data = await postJson('inspect', { file: flow.base64, name: 'pasted-text.txt' });
      if (token !== flow.token) return;
      flow.inspect = data;
      flow.phase = 'inspected';
      flow.error = '';
      renderFlow('text');
      announceInspection(data);
      focusHeading('text');
    } catch (err) {
      if (token !== flow.token) return;
      flow.phase = 'idle';
      flow.error = messageOf(err);
      renderFlow('text');
      announce(`Could not check the text. ${flow.error}`);
    }
  }

  async function cleanFlow(mode) {
    const flow = state[mode];
    if (!state.meta || !flow.inspect || flow.phase !== 'inspected') return;
    const kind = flow.inspect.kind;
    if (!kind || kind === 'unknown') return;

    const token = flow.token;
    flow.phase = 'cleaning';
    flow.error = '';
    renderFlow(mode);
    announce('Cleaning. This may take a moment for larger files.');

    try {
      const name = mode === 'text' ? 'pasted-text.txt' : flow.file.name;
      const data = await postJson('clean', {
        file: flow.base64,
        name,
        options: optionsFor(flow, kind),
      });
      if (token !== flow.token) return;
      if (!data || typeof data.cleaned !== 'string') {
        throw new Error('The cleaning engine returned an incomplete result.');
      }
      flow.clean = data;
      flow.cleanedBytes = base64ToBytes(data.cleaned);
      flow.cleanedText = data.kind === 'text' ? new TextDecoder('utf-8').decode(flow.cleanedBytes) : '';
      flow.phase = 'cleaned';
      flow.error = '';
      renderFlow(mode);
      const summary = inspectSummary(flow.inspect);
      announce(summary.title === 'Marks found'
        ? 'Clean complete. Your cleaned copy is ready to download.'
        : 'Clean complete. The copy is ready to download.');
      focusHeading(mode);
    } catch (err) {
      if (token !== flow.token) return;
      flow.phase = 'inspected';
      flow.error = messageOf(err);
      renderFlow(mode);
      announce(`Cleaning failed. ${flow.error}`);
    }
  }

  function downloadCleaned(mode) {
    const flow = state[mode];
    if (!flow.cleanedBytes) return;
    const originalName = mode === 'text' ? 'pasted-text.txt' : flow.file.name;
    const name = cleanedName(originalName);
    const isText = mode === 'text' || (flow.clean && flow.clean.kind === 'text');
    const type = isText ? 'text/plain;charset=utf-8' : ((flow.file && flow.file.type) || 'application/octet-stream');
    const blob = new Blob([flow.cleanedBytes], { type });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 10000);
    announce(`Downloading ${name}.`);
  }

  async function copyCleaned(mode) {
    const flow = state[mode];
    const text = flow.cleanedText;
    // An empty result is legitimate (e.g. the input was only invisible marks).
    if (!flow.cleanedBytes || typeof text !== 'string') return;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.className = 'visually-hidden';
        document.body.appendChild(ta);
        ta.select();
        const ok = document.execCommand('copy');
        ta.remove();
        if (!ok) throw new Error('copy failed');
      }
      flashCopied(mode);
      announce('Cleaned text copied to the clipboard.');
    } catch {
      announce('Could not copy automatically. Select the cleaned text and copy it.');
    }
  }

  function flashCopied(mode) {
    const label = ROOTS[mode].querySelector('[data-copy-label]');
    if (!label) return;
    const original = label.textContent;
    label.textContent = 'Copied';
    window.setTimeout(() => {
      if (label.isConnected) label.textContent = original;
    }, 1800);
  }

  // ----------------------------------------------------------------- events

  function onToolClick(event) {
    const target = event.target instanceof Element ? event.target.closest('[data-action]') : null;
    if (!target || !TOOL.contains(target)) return;
    const mode = target.closest('#panel-text') ? 'text' : 'file';
    switch (target.dataset.action) {
      case 'browse':
        FILE_INPUT.click();
        break;
      case 'reset':
        resetFlow(mode);
        break;
      case 'retry-meta':
        loadMeta();
        break;
      case 'retry-file':
        if (state.file.file) inspectFile(state.file.file);
        break;
      case 'inspect-text':
        inspectText();
        break;
      case 'edit-text':
        editText();
        break;
      case 'clean':
        cleanFlow(mode);
        break;
      case 'download':
        downloadCleaned(mode);
        break;
      case 'copy':
        copyCleaned(mode);
        break;
      default:
        break;
    }
  }

  function onToolChange(event) {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.type !== 'checkbox' || !input.dataset.option) return;
    const mode = input.closest('#panel-text') ? 'text' : 'file';
    state[mode].options[input.dataset.option] = input.checked;
  }

  function onToolInput(event) {
    const target = event.target;
    if (target instanceof HTMLTextAreaElement && target.id === 'text-input') {
      state.text.input = target.value;
      updateTextForm();
    }
  }

  function hasFiles(event) {
    const types = event.dataTransfer && event.dataTransfer.types;
    if (!types) return false;
    return typeof types.includes === 'function' ? types.includes('Files') : Array.prototype.indexOf.call(types, 'Files') >= 0;
  }

  function bindEvents() {
    TOOL.addEventListener('click', onToolClick);
    TOOL.addEventListener('change', onToolChange);
    TOOL.addEventListener('input', onToolInput);

    FILE_INPUT.addEventListener('change', () => {
      const file = FILE_INPUT.files && FILE_INPUT.files[0];
      FILE_INPUT.value = '';
      if (file) {
        setMode('file');
        inspectFile(file);
      }
    });

    for (const mode of ['file', 'text']) {
      TABS[mode].addEventListener('click', () => setMode(mode));
      TABS[mode].addEventListener('keydown', (event) => {
        let next = null;
        if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = mode === 'file' ? 'text' : 'file';
        else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = mode === 'file' ? 'text' : 'file';
        else if (event.key === 'Home') next = 'file';
        else if (event.key === 'End') next = 'text';
        if (!next) return;
        event.preventDefault();
        setMode(next, true);
      });
    }

    ROOTS.file.addEventListener('dragover', (event) => {
      const dz = event.target instanceof Element ? event.target.closest('.dropzone') : null;
      if (dz) {
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
        dz.classList.add('is-dragging');
      }
    });
    ROOTS.file.addEventListener('dragleave', (event) => {
      const dz = event.target instanceof Element ? event.target.closest('.dropzone') : null;
      if (dz && !(event.relatedTarget instanceof Node && dz.contains(event.relatedTarget))) {
        dz.classList.remove('is-dragging');
      }
    });
    ROOTS.file.addEventListener('drop', (event) => {
      const files = event.dataTransfer && event.dataTransfer.files;
      if (!files || !files.length) return;
      event.preventDefault();
      event.stopPropagation();
      const dz = event.target instanceof Element ? event.target.closest('.dropzone') : null;
      if (dz) dz.classList.remove('is-dragging');
      setMode('file');
      inspectFile(files[0]);
    });

    // A file dropped anywhere else on the page should still be treated as
    // "clean this file", never as the browser navigating to it.
    window.addEventListener('dragover', (event) => {
      if (hasFiles(event)) event.preventDefault();
    });
    window.addEventListener('drop', (event) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      const files = event.dataTransfer && event.dataTransfer.files;
      if (!files || !files.length) return;
      if (!state.meta) return;
      setMode('file');
      inspectFile(files[0]);
    });
  }

  function init() {
    bindEvents();
    setMode('file');
    loadMeta();
  }

  init();
})();
