/* blank. search — frontend logic (no dependencies, no tracking) */
(() => {
  'use strict';

  const CATEGORIES = [
    { id: 'general', label: 'Web' },
    { id: 'images', label: 'Images' },
    { id: 'news', label: 'News' },
    { id: 'it', label: 'Code' },
    { id: 'local', label: 'Local' },
  ];
  const RECENT_KEY = 'blank.search.recent.v1';
  const MAX_TITLE = 500;
  const MAX_CONTENT = 500000;
  const DOCS_PAGE_SIZE = 25;
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

  const body = document.body;
  const form = document.getElementById('search-form');
  const input = document.getElementById('q');
  const clearBtn = document.getElementById('clear-q');
  const categoryNav = document.getElementById('categories');
  const recentBox = document.getElementById('recent');
  const recentList = document.getElementById('recent-list');
  const clearRecentBtn = document.getElementById('clear-recent');
  const searchArea = document.getElementById('search-area');
  const statusEl = document.getElementById('status');
  const noticeEl = document.getElementById('notice');
  const resultsEl = document.getElementById('results');
  const skeletonEl = document.getElementById('skeleton');
  const loadMoreBtn = document.getElementById('load-more');
  const moreStatus = document.getElementById('more-status');
  const servicePill = document.getElementById('service-status');
  const indexCountEl = document.getElementById('index-count');
  const openIndexBtn = document.getElementById('open-index');
  const indexDialog = document.getElementById('index-dialog');
  const closeIndexBtn = document.getElementById('close-index');
  const indexSub = document.getElementById('index-sub');
  const fetchForm = document.getElementById('fetch-form');
  const fetchInput = document.getElementById('fetch-url');
  const fetchBtn = document.getElementById('fetch-btn');
  const docsStatus = document.getElementById('docs-status');
  const docsList = document.getElementById('docs-list');
  const docsPages = document.getElementById('docs-pages');
  const docsPrev = document.getElementById('docs-prev');
  const docsNext = document.getElementById('docs-next');
  const toastsEl = document.getElementById('toasts');

  const state = {
    category: 'general',
    query: '',
    page: 1,
    hasMore: false,
    loading: false,
    requestId: 0,
    controller: null,
    results: [],
    indexed: 0,
  };
  let docsRequestId = 0;
  let docsOffset = 0;
  let docsTotal = 0;
  let docsLoading = false;

  // ------------------------------------------------------------------ //
  // Small DOM + format helpers
  // ------------------------------------------------------------------ //

  function appendChildren(node, children) {
    for (const child of children) {
      if (child === null || child === undefined || child === false) continue;
      if (Array.isArray(child)) { appendChildren(node, child); continue; }
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'dataset') Object.assign(node.dataset, value);
      else if (key.startsWith('on') && typeof value === 'function') {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (key in node) {
        try { node[key] = value; } catch { node.setAttribute(key, value); }
      } else {
        node.setAttribute(key, value === true ? '' : String(value));
      }
    }
    appendChildren(node, children);
    return node;
  }

  function categoryLabel(id) {
    const found = CATEGORIES.find((c) => c.id === id);
    return found ? found.label : id;
  }

  function displayDomain(url) {
    try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return url; }
  }

  function resultUrlKey(url) {
    try {
      const address = new URL(url);
      address.hash = '';
      address.pathname = address.pathname.replace(/\/+$/, '') || '/';
      return address.href;
    } catch {
      return url;
    }
  }

  function formatDate(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }

  function formatChars(count) {
    const n = Number(count) || 0;
    return `${n.toLocaleString()} char${n === 1 ? '' : 's'}`;
  }

  function escapeRegExp(text) {
    return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function highlightTerms(query) {
    const seen = new Set();
    const terms = [];
    for (const match of query.match(/[\p{L}\p{N}_]+/gu) || []) {
      const key = match.toLocaleLowerCase();
      if (key.length < 2 || seen.has(key)) continue;
      seen.add(key);
      terms.push(match);
      if (terms.length >= 12) break;
    }
    return terms.sort((a, b) => b.length - a.length);
  }

  function appendHighlighted(node, text, terms) {
    const value = String(text ?? '');
    if (!terms.length) { node.textContent = value; return; }
    const pattern = new RegExp(`(${terms.map(escapeRegExp).join('|')})`, 'gi');
    value.split(pattern).forEach((part, index) => {
      if (!part) return;
      if (index % 2 === 1) node.append(el('mark', { text: part }));
      else node.append(document.createTextNode(part));
    });
  }

  async function errorMessage(response, fallback) {
    try {
      const data = await response.json();
      if (typeof data.detail === 'string') return data.detail;
      if (Array.isArray(data.detail) && data.detail.length && typeof data.detail[0]?.msg === 'string') {
        return data.detail[0].msg;
      }
    } catch { /* ignore parse errors */ }
    return fallback || `Request failed (HTTP ${response.status})`;
  }

  function toast(message, isError = false) {
    const item = el('div', { class: `toast${isError ? ' error' : ''}`, role: 'status', text: message });
    toastsEl.append(item);
    window.setTimeout(() => {
      item.classList.add('leaving');
      window.setTimeout(() => item.remove(), 240);
    }, 3200);
  }

  // ------------------------------------------------------------------ //
  // Service status + index counter
  // ------------------------------------------------------------------ //

  function setServicePill(online, title) {
    servicePill.classList.toggle('online', online === true);
    servicePill.classList.toggle('offline', online === false);
    servicePill.classList.remove('checking');
    servicePill.textContent = online === true ? 'SearXNG online' : 'SearXNG offline';
    servicePill.title = title || (online === true
      ? 'Web search is ready.'
      : 'Web search is offline. Your local index still works.');
  }

  function setIndexedCount(total) {
    state.indexed = Math.max(0, Number(total) || 0);
    indexCountEl.textContent = String(state.indexed);
  }

  async function refreshStatus() {
    try {
      const response = await fetch('/status', { cache: 'no-store' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      setIndexedCount(data.indexed);
      setServicePill(Boolean(data.searxng));
    } catch {
      setServicePill(false, 'Cannot reach the local server.');
    }
  }

  async function refreshIndexCount() {
    try {
      const response = await fetch('/documents?limit=1', { cache: 'no-store' });
      if (!response.ok) return;
      const data = await response.json();
      setIndexedCount(data.total);
    } catch { /* offline; ignore */ }
  }

  // ------------------------------------------------------------------ //
  // Recent searches (stored locally only)
  // ------------------------------------------------------------------ //

  function readRecent() {
    try {
      const parsed = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]');
      if (!Array.isArray(parsed)) return [];
      return parsed
        .filter((item) => item && typeof item.q === 'string' && CATEGORIES.some((c) => c.id === item.category))
        .slice(0, 8);
    } catch { return []; }
  }

  function saveRecent(q, category) {
    const next = [{ q, category }, ...readRecent().filter((item) => !(item.q === q && item.category === category))].slice(0, 8);
    try { localStorage.setItem(RECENT_KEY, JSON.stringify(next)); } catch { /* private mode */ }
    renderRecent();
  }

  function renderRecent() {
    const items = readRecent();
    const show = items.length > 0 && !body.classList.contains('searched');
    recentBox.hidden = !show;
    recentList.replaceChildren();
    if (!show) return;
    for (const item of items) {
      const chip = el('button', { type: 'button', class: 'recent-chip' });
      chip.setAttribute('aria-label', `Search again for ${item.q} in ${categoryLabel(item.category)}`);
      chip.append(el('span', { text: item.q }));
      if (item.category !== 'general') chip.append(el('span', { class: 'recent-cat', text: categoryLabel(item.category) }));
      chip.addEventListener('click', () => {
        setCategory(item.category);
        input.value = item.q;
        updateClearButton();
        startNewSearch({ push: true });
      });
      recentList.append(chip);
    }
  }

  // ------------------------------------------------------------------ //
  // Categories + URL state
  // ------------------------------------------------------------------ //

  function setCategory(id) {
    if (!CATEGORIES.some((c) => c.id === id)) id = 'general';
    state.category = id;
    for (const btn of categoryNav.children) {
      const active = btn.dataset.category === id;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    }
    resultsEl.classList.toggle('mode-images', id === 'images');
  }

  function syncUrl(push) {
    const params = new URLSearchParams();
    if (body.classList.contains('searched') && state.query) {
      params.set('q', state.query);
      if (state.category !== 'general') params.set('category', state.category);
    }
    const url = `${location.pathname}${params.toString() ? `?${params}` : ''}`;
    if (url === `${location.pathname}${location.search}`) return;
    if (push) history.pushState({ q: state.query, category: state.category }, '', url);
    else history.replaceState({ q: state.query, category: state.category }, '', url);
  }

  function onCategoryClick(id) {
    if (state.category === id) return;
    setCategory(id);
    if (input.value.trim()) {
      startNewSearch({ push: true });
    } else if (!body.classList.contains('searched')) {
      state.query = '';
      syncUrl(false);
    }
  }

  // ------------------------------------------------------------------ //
  // Search
  // ------------------------------------------------------------------ //

  function updateClearButton() {
    clearBtn.hidden = input.value.length === 0;
  }

  function cancelActiveRequest() {
    state.requestId += 1;
    state.controller?.abort();
    state.controller = null;
    state.loading = false;
    statusEl.removeAttribute('data-loading');
    statusEl.textContent = '';
  }

  function resetToHome() {
    cancelActiveRequest();
    body.classList.remove('searched');
    state.query = '';
    state.page = 1;
    state.hasMore = false;
    state.results = [];
    input.value = '';
    updateClearButton();
    searchArea.hidden = true;
    resultsEl.replaceChildren();
    skeletonEl.hidden = true;
    noticeEl.hidden = true;
    loadMoreBtn.hidden = true;
    moreStatus.hidden = true;
    document.title = 'blank. search';
    renderRecent();
  }

  function startNewSearch({ push = true } = {}) {
    const q = input.value.trim();
    if (!q) { input.focus(); return; }
    state.query = q;
    state.page = 1;
    state.hasMore = false;
    state.results = [];
    body.classList.add('searched');
    recentBox.hidden = true;
    saveRecent(q, state.category);
    syncUrl(push);
    runSearch(q, { page: 1, append: false });
    if (window.scrollY > 0) window.scrollTo({ top: 0, behavior: reducedMotion.matches ? 'auto' : 'smooth' });
  }

  function showNotice(text) {
    if (!text) { noticeEl.hidden = true; noticeEl.textContent = ''; return; }
    noticeEl.textContent = text;
    noticeEl.hidden = false;
  }

  async function runSearch(q, { page = 1, append = false } = {}) {
    const requestId = ++state.requestId;
    state.controller?.abort();
    const controller = new AbortController();
    state.controller = controller;
    state.loading = true;
    state.query = q;
    moreStatus.hidden = true;
    moreStatus.textContent = '';

    if (!append) {
      state.page = 1;
      state.hasMore = false;
      state.results = [];
      resultsEl.replaceChildren();
      showNotice('');
      loadMoreBtn.hidden = true;
      skeletonEl.hidden = false;
      statusEl.textContent = 'Searching…';
      statusEl.dataset.loading = 'true';
      searchArea.hidden = false;
      searchArea.setAttribute('aria-busy', 'true');
      document.title = `${q} — blank. search`;
    } else {
      loadMoreBtn.setAttribute('aria-disabled', 'true');
      loadMoreBtn.textContent = 'Loading more…';
    }

    const params = new URLSearchParams({ q, category: state.category, page: String(page) });
    try {
      const response = await fetch(`/search?${params}`, { signal: controller.signal, cache: 'no-store' });
      if (requestId !== state.requestId) return;
      if (!response.ok) throw new Error(await errorMessage(response));
      const data = await response.json();
      if (requestId !== state.requestId) return;

      if (data.warning) {
        setServicePill(false);
        if (append) {
          moreStatus.textContent = data.warning;
          moreStatus.hidden = false;
          return;
        }
      } else if (state.category !== 'local') {
        setServicePill(true);
      }

      const seen = new Set(state.results.map((result) => resultUrlKey(result.url)));
      const items = [];
      for (const result of Array.isArray(data.results) ? data.results : []) {
        const key = resultUrlKey(result.url);
        if (seen.has(key)) continue;
        seen.add(key);
        items.push(result);
      }
      state.page = Number(data.page) || page;
      state.hasMore = Boolean(data.has_more);
      state.results = append ? state.results.concat(items) : items;
      skeletonEl.hidden = true;

      if (!append) {
        resultsEl.replaceChildren();
        if (state.results.length === 0) renderEmpty();
      }
      const firstNewLink = renderResults(items);

      const total = state.results.length;
      const count = `${total} result${total === 1 ? '' : 's'}`;
      statusEl.textContent = append && items.length === 0 ? `${count} · No new results on this page` : count;
      statusEl.removeAttribute('data-loading');
      const moveFocus = append && loadMoreBtn.matches(':focus-visible');
      loadMoreBtn.hidden = !state.hasMore;
      if (moveFocus && firstNewLink) firstNewLink.focus();
      else if (moveFocus && !state.hasMore) statusEl.focus();

      if (data.warning) {
        const localShown = state.results.some((item) => item.source === 'local');
        showNotice(`${data.warning}${localShown ? ' Local results are still shown.' : ''}`);
      } else {
        showNotice('');
      }
    } catch (error) {
      if (error.name === 'AbortError' || requestId !== state.requestId) return;
      skeletonEl.hidden = true;
      statusEl.removeAttribute('data-loading');
      if (append) {
        moreStatus.textContent = `Could not load more: ${error.message || 'request failed'}`;
        moreStatus.hidden = false;
      } else {
        statusEl.textContent = '';
        loadMoreBtn.hidden = true;
        state.hasMore = false;
        resultsEl.replaceChildren();
        renderErrorState();
      }
    } finally {
      if (requestId === state.requestId) {
        state.loading = false;
        loadMoreBtn.removeAttribute('aria-disabled');
        loadMoreBtn.textContent = 'Load more results';
        searchArea.removeAttribute('aria-busy');
        if (state.controller === controller) state.controller = null;
      }
    }
  }

  function renderEmpty() {
    const isLocal = state.category === 'local';
    const box = el('div', { class: 'empty' });
    box.append(el('h2', { class: 'empty-title', text: `No results for “${state.query}”` }));
    box.append(el('p', {
      class: 'empty-text',
      text: isLocal
        ? 'Nothing in your local index matches this search. Try the web, or index a page from the Local index panel.'
        : 'Try fewer or different keywords, or switch to another category.',
    }));
    const btn = el('button', { type: 'button', class: 'ghost-btn accent', text: isLocal ? 'Search the web instead' : 'Search local index instead' });
    btn.addEventListener('click', () => {
      setCategory(isLocal ? 'general' : 'local');
      startNewSearch({ push: true });
    });
    box.append(btn);
    resultsEl.append(box);
  }

  function renderErrorState() {
    const box = el('div', { class: 'empty error' });
    box.append(el('h2', { class: 'empty-title', text: 'Search failed' }));
    box.append(el('p', { class: 'empty-text', text: 'Could not get results from the local server. Check that it is running and try again.' }));
    const btn = el('button', { type: 'button', class: 'ghost-btn accent', text: 'Try again' });
    btn.addEventListener('click', () => runSearch(state.query, { page: 1, append: false }));
    box.append(btn);
    resultsEl.append(box);
  }

  // ------------------------------------------------------------------ //
  // Rendering results
  // ------------------------------------------------------------------ //

  function renderResults(items) {
    if (!items.length) return null;
    const terms = highlightTerms(state.query);
    const fragment = document.createDocumentFragment();
    for (const item of items) {
      fragment.append(state.category === 'images' ? createImageResult(item, terms) : createResult(item, terms));
    }
    const firstLink = fragment.querySelector('.result-title a, .img-title');
    resultsEl.append(fragment);
    return firstLink;
  }

  function createIndexButton(item) {
    const btn = el('button', {
      type: 'button',
      class: 'result-index-btn',
      text: '+ Index',
      title: 'Save this result (title and snippet) to your local index',
    });
    btn.setAttribute('aria-label', `Index ${item.title || item.url} in local index`);
    btn.addEventListener('click', async (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (btn.disabled || btn.classList.contains('saved')) return;
      btn.disabled = true;
      btn.textContent = 'Saving…';
      try {
        const response = await fetch('/index', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            url: item.url,
            title: (item.title || item.url).slice(0, MAX_TITLE),
            content: (item.content || item.title || item.url).slice(0, MAX_CONTENT),
          }),
        });
        if (!response.ok) throw new Error(await errorMessage(response));
        btn.classList.add('saved');
        btn.textContent = 'Indexed ✓';
        btn.disabled = false;
        btn.setAttribute('aria-label', 'Saved to local index');
        toast('Saved to local index');
        refreshIndexCount();
      } catch (error) {
        btn.disabled = false;
        btn.textContent = '+ Index';
        toast(`Could not index: ${error.message || 'request failed'}`, true);
      }
    });
    return btn;
  }

  function createResult(item, terms) {
    const isLocal = item.source === 'local';
    const article = el('article', { class: `result${isLocal ? ' is-local' : ''}` });
    const top = el('div', { class: 'result-top' });
    top.append(el('span', { class: `badge ${isLocal ? 'local' : 'web'}`, text: isLocal ? 'Local' : 'Web' }));
    top.append(el('span', { class: 'domain', text: displayDomain(item.url) }));
    const date = formatDate(item.published_at);
    if (date) {
      top.append(el('span', { class: 'dot', text: '·', 'aria-hidden': 'true' }));
      top.append(el('span', { class: 'result-date', text: date }));
    }
    if (!isLocal) top.append(createIndexButton(item));
    article.append(top);

    const heading = el('h2', { class: 'result-title' });
    const link = el('a', { href: item.url, target: '_blank', rel: 'noopener noreferrer nofollow' });
    appendHighlighted(link, item.title || item.url, terms);
    heading.append(link);
    article.append(heading);

    if (item.content) {
      const snippet = el('p', { class: 'result-snippet' });
      appendHighlighted(snippet, item.content, terms);
      article.append(snippet);
    }
    article.append(el('div', { class: 'result-url', text: item.url }));
    return article;
  }

  function createImageResult(item, terms) {
    const article = el('article', { class: 'result img-result' });
    const thumb = el('a', {
      class: 'thumb', href: item.url, target: '_blank',
      rel: 'noopener noreferrer nofollow', tabIndex: -1, 'aria-hidden': 'true',
    });
    if (item.thumbnail) {
      const img = el('img', { src: item.thumbnail, alt: '', loading: 'lazy', decoding: 'async', referrerPolicy: 'no-referrer' });
      img.addEventListener('error', () => { article.classList.add('no-thumb'); img.remove(); });
      thumb.append(img);
    } else {
      article.classList.add('no-thumb');
    }
    article.append(thumb);

    const meta = el('div', { class: 'img-meta' });
    const title = el('a', {
      class: 'img-title', href: item.url, target: '_blank',
      rel: 'noopener noreferrer nofollow', title: item.title || item.url,
    });
    appendHighlighted(title, item.title || item.url, terms);
    meta.append(title);
    meta.append(el('span', { class: 'domain', text: displayDomain(item.url) }));
    article.append(meta);
    return article;
  }

  // ------------------------------------------------------------------ //
  // Local index dialog
  // ------------------------------------------------------------------ //

  function updateDocsNavigation() {
    docsPages.hidden = docsTotal <= DOCS_PAGE_SIZE;
    docsPrev.setAttribute('aria-disabled', String(docsLoading || docsOffset === 0));
    docsNext.setAttribute('aria-disabled', String(docsLoading || docsOffset + DOCS_PAGE_SIZE >= docsTotal));
  }

  async function loadDocuments(offset = docsOffset) {
    const requestId = ++docsRequestId;
    docsLoading = true;
    updateDocsNavigation();
    docsStatus.classList.remove('error');
    docsStatus.textContent = 'Loading…';
    docsStatus.dataset.loading = 'true';
    try {
      const params = new URLSearchParams({ limit: DOCS_PAGE_SIZE, offset });
      const response = await fetch(`/documents?${params}`, { cache: 'no-store' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      if (requestId !== docsRequestId) return;
      const total = Number(data.total) || 0;
      const lastOffset = Math.floor(Math.max(0, total - 1) / DOCS_PAGE_SIZE) * DOCS_PAGE_SIZE;
      if (offset > lastOffset) return await loadDocuments(lastOffset);
      docsOffset = offset;
      docsTotal = total;
      renderDocuments(Array.isArray(data.items) ? data.items : [], total);
    } catch {
      if (requestId !== docsRequestId) return;
      docsStatus.classList.add('error');
      docsStatus.textContent = 'Could not load the local index.';
    } finally {
      if (requestId === docsRequestId) {
        docsLoading = false;
        docsStatus.removeAttribute('data-loading');
        updateDocsNavigation();
      }
    }
  }

  function renderDocuments(items, total) {
    setIndexedCount(total);
    indexSub.textContent = total === 0
      ? 'Pages stored only on this machine.'
      : `${total} page${total === 1 ? '' : 's'} stored only on this machine.`;
    const first = docsOffset + 1;
    const range = items.length === 1 ? String(first) : `${first}–${docsOffset + items.length}`;
    docsStatus.textContent = total === 0 ? '' : `${range} of ${total} indexed`;
    docsList.replaceChildren();
    if (!items.length) {
      docsList.append(el('li', {
        class: 'docs-empty',
        text: 'Nothing indexed yet. Add a URL above, or press “+ Index” on any web result.',
      }));
      return;
    }
    for (const doc of items) docsList.append(createDocItem(doc));
  }

  function createDocItem(doc) {
    const item = el('li', { class: 'doc' });
    const main = el('div', { class: 'doc-main' });
    main.append(el('a', {
      class: 'doc-title', href: doc.url, target: '_blank',
      rel: 'noopener noreferrer nofollow', text: doc.title || doc.url,
    }));
    main.append(el('span', { class: 'doc-url', text: doc.url }));
    main.append(el('span', { class: 'doc-meta', text: `Indexed ${formatDate(doc.indexed_at)} · ${formatChars(doc.chars)}` }));
    const remove = el('button', { type: 'button', class: 'doc-remove', text: 'Remove' });
    remove.setAttribute('aria-label', `Remove ${doc.title || doc.url} from local index`);
    remove.addEventListener('click', async () => {
      if (remove.disabled) return;
      remove.disabled = true;
      remove.textContent = 'Removing…';
      try {
        const response = await fetch(`/index?url=${encodeURIComponent(doc.url)}`, { method: 'DELETE' });
        if (!response.ok) throw new Error(await errorMessage(response));
        toast('Removed from local index');
        await loadDocuments();
      } catch (error) {
        remove.disabled = false;
        remove.textContent = 'Remove';
        toast(`Could not remove: ${error.message || 'request failed'}`, true);
      }
    });
    item.append(main, remove);
    return item;
  }

  // ------------------------------------------------------------------ //
  // Events + init
  // ------------------------------------------------------------------ //

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    startNewSearch({ push: true });
  });
  input.addEventListener('input', updateClearButton);
  input.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    if (input.value) { input.value = ''; updateClearButton(); }
    else input.blur();
  });
  clearBtn.addEventListener('click', () => {
    input.value = '';
    updateClearButton();
    input.focus();
  });
  loadMoreBtn.addEventListener('click', () => {
    if (state.loading || !state.hasMore || !state.query) return;
    runSearch(state.query, { page: state.page + 1, append: true });
  });
  clearRecentBtn.addEventListener('click', () => {
    try { localStorage.removeItem(RECENT_KEY); } catch { /* ignore */ }
    renderRecent();
  });
  document.addEventListener('keydown', (event) => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    if (indexDialog.open) return;
    const target = event.target;
    const typing = target instanceof HTMLElement
      && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable);
    if (event.key === '/' && !typing) {
      event.preventDefault();
      input.focus();
      input.select();
    }
  });
  window.addEventListener('popstate', () => {
    const params = new URLSearchParams(location.search);
    const q = (params.get('q') || '').trim().slice(0, 300);
    const category = CATEGORIES.some((c) => c.id === params.get('category')) ? params.get('category') : 'general';
    setCategory(category);
    if (q) {
      input.value = q;
      updateClearButton();
      state.query = q;
      body.classList.add('searched');
      recentBox.hidden = true;
      runSearch(q, { page: 1, append: false });
    } else {
      resetToHome();
    }
  });

  openIndexBtn.addEventListener('click', () => {
    if (!indexDialog.open) indexDialog.showModal();
    loadDocuments(0);
    fetchInput.focus();
  });
  for (const [button, direction] of [[docsPrev, -1], [docsNext, 1]]) {
    button.addEventListener('click', () => {
      if (button.getAttribute('aria-disabled') === 'true') return;
      loadDocuments(docsOffset + direction * DOCS_PAGE_SIZE);
    });
  }
  closeIndexBtn.addEventListener('click', () => indexDialog.close());
  indexDialog.addEventListener('click', (event) => {
    if (event.target !== indexDialog) return;
    const rect = indexDialog.getBoundingClientRect();
    const inside = event.clientX >= rect.left && event.clientX <= rect.right
      && event.clientY >= rect.top && event.clientY <= rect.bottom;
    if (!inside) indexDialog.close();
  });
  fetchForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const url = fetchInput.value.trim();
    if (!url || fetchBtn.disabled) return;
    const originalLabel = fetchBtn.textContent;
    fetchBtn.disabled = true;
    fetchBtn.textContent = 'Fetching…';
    docsStatus.classList.remove('error');
    docsStatus.textContent = 'Fetching and extracting readable text…';
    docsStatus.dataset.loading = 'true';
    try {
      const response = await fetch('/fetch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url }),
      });
      if (!response.ok) {
        let message = await errorMessage(response, 'Could not index that URL.');
        if (message.startsWith('Input should be a valid URL')) message = 'Enter a valid http(s) URL.';
        throw new Error(message);
      }
      const data = await response.json();
      fetchInput.value = '';
      toast(`Indexed “${data.title}”`);
      await loadDocuments(0);
    } catch (error) {
      docsStatus.removeAttribute('data-loading');
      docsStatus.classList.add('error');
      docsStatus.textContent = error.message || 'Could not index that URL.';
    } finally {
      fetchBtn.disabled = false;
      fetchBtn.textContent = originalLabel;
    }
  });

  for (const cat of CATEGORIES) {
    const btn = el('button', { type: 'button', class: 'cat', text: cat.label, 'data-category': cat.id, 'aria-pressed': 'false' });
    btn.addEventListener('click', () => onCategoryClick(cat.id));
    categoryNav.append(btn);
  }

  const initial = new URLSearchParams(location.search);
  const initialQ = (initial.get('q') || '').trim().slice(0, 300);
  const initialCategory = CATEGORIES.some((c) => c.id === initial.get('category')) ? initial.get('category') : 'general';
  setCategory(initialCategory);
  if (initialQ) {
    input.value = initialQ;
    updateClearButton();
    state.query = initialQ;
    body.classList.add('searched');
    recentBox.hidden = true;
    searchArea.hidden = false;
    runSearch(initialQ, { page: 1, append: false });
  } else {
    renderRecent();
  }
  updateClearButton();
  refreshStatus();
  window.setInterval(() => { if (!document.hidden) refreshStatus(); }, 60000);
})();
