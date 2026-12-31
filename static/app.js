(() => {
  const search = document.querySelector('#game-search');
  const rating = document.querySelector('#rating-filter');
  const sort = document.querySelector('#sort-order');
  const list = document.querySelector('#list-results .board-list');
  const groups = {
    recommended: ['great', 'good'],
    playable: ['playable'],
    issues: ['issues', 'broken'],
    unknown: ['none', 'untested', 'pending', 'error', ''],
  };

  const num = (el, key) => Number(el.dataset[key] || 0);

  const syncURL = () => {
    if (!search || !rating) return;
    const params = new URLSearchParams(window.location.search);
    const q = search.value.trim();
    if (q) params.set('q', q); else params.delete('q');
    if (rating.value && rating.value !== 'all') params.set('rating', rating.value); else params.delete('rating');
    if (sort && sort.value && sort.value !== 'rank') params.set('sort', sort.value); else params.delete('sort');
    const query = params.toString();
    const next = window.location.pathname + (query ? `?${query}` : '') + window.location.hash;
    window.history.replaceState(null, '', next);
  };

  const applySort = () => {
    if (!list || !sort) return;
    const rows = Array.from(list.querySelectorAll('.game-row'));
    const mode = sort.value;
    rows.sort((a, b) => {
      if (mode === 'stars') return (num(b, 'stars') - num(a, 'stars')) || (num(a, 'rank') - num(b, 'rank'));
      if (mode === 'downloads') return (num(b, 'downloads') - num(a, 'downloads')) || (num(a, 'rank') - num(b, 'rank'));
      if (mode === 'week') return (num(b, 'week') - num(a, 'week')) || (num(a, 'rank') - num(b, 'rank'));
      return num(a, 'rank') - num(b, 'rank');
    });
    const frag = document.createDocumentFragment();
    rows.forEach(row => frag.appendChild(row));
    list.appendChild(frag);
  };

  const filter = (updateHistory = true) => {
    if (!search || !rating) return;
    const query = search.value.trim().toLocaleLowerCase();
    let visible = 0;
    const rows = document.querySelectorAll('#list-results .game-row');
    rows.forEach(row => {
      const hay = `${row.dataset.title || ''} ${row.dataset.genres || ''}`.toLocaleLowerCase();
      const matchesQuery = !query || hay.includes(query);
      const matchesRating = rating.value === 'all' || (groups[rating.value] || []).includes(row.dataset.status || '');
      row.hidden = !(matchesQuery && matchesRating);
      if (!row.hidden) visible++;
    });
    const count = document.querySelector('[data-results-count]');
    if (count) count.textContent = query || rating.value !== 'all' ? `${visible} of ${rows.length} games` : `${rows.length} games`;
    const empty = document.querySelector('.filter-empty');
    if (empty) empty.hidden = visible > 0 || rows.length === 0;
    if (updateHistory) syncURL();
  };

  if (search && rating) {
    const params = new URLSearchParams(window.location.search);
    if (params.get('q')) search.value = params.get('q');
    if (params.get('rating') && rating.querySelector(`option[value="${CSS.escape(params.get('rating'))}"]`)) {
      rating.value = params.get('rating');
    }
    if (sort && params.get('sort') && sort.querySelector(`option[value="${CSS.escape(params.get('sort'))}"]`)) {
      sort.value = params.get('sort');
      applySort();
    }
  }

  search?.addEventListener('input', () => filter(true));
  rating?.addEventListener('change', () => filter(true));
  sort?.addEventListener('change', () => { applySort(); syncURL(); });
  document.addEventListener('click', event => {
    if (event.target.closest('[data-clear-filters]')) {
      search.value = '';
      rating.value = 'all';
      if (sort) { sort.value = 'rank'; applySort(); }
      filter(true);
      search.focus();
    }
  });
  // Replace failed cover images with a quiet title initial.
  document.addEventListener('error', event => {
    const img = event.target;
    if (!(img instanceof HTMLImageElement) || !img.closest('.thumb')) return;
    const fallback = document.createElement('span');
    fallback.className = 'thumb-fallback';
    fallback.textContent = img.closest('.game-row')?.querySelector('.game-title')?.textContent.trim().charAt(0) || 'A';
    img.replaceWith(fallback);
  }, true);
  filter(false);
})();
