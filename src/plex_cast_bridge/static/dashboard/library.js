export function initLibrary({ $, api, announce, getSelected, onPlayback }) {
  const DEBOUNCE_MS = 280;
  let kind = 'artists';
  let query = '';
  let filterArtist = '';
  let filterAlbum = '';
  let searchTimer = null;
  let loading = false;

  function setKind(next) {
    kind = next;
    document.querySelectorAll('[data-library-kind]').forEach((btn) => {
      const active = btn.getAttribute('data-library-kind') === kind;
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
      btn.tabIndex = active ? 0 : -1;
    });
    renderBreadcrumb();
    loadBrowse();
  }

  function renderBreadcrumb() {
    const el = $('libraryBreadcrumb');
    if (!el) return;
    const parts = [];
    if (filterArtist) parts.push(filterArtist);
    if (filterAlbum) parts.push(filterAlbum);
    el.textContent = parts.length ? `Browsing: ${parts.join(' · ')}` : '';
  }

  function browseQuery() {
    const bits = [query.trim(), filterArtist, filterAlbum].filter(Boolean);
    return bits.join(' ').trim();
  }

  async function loadBrowse() {
    const list = $('libraryList');
    const status = $('libraryStatus');
    if (!list || !status) return;
    if (loading) return;
    loading = true;
    status.textContent = 'Loading…';
    list.replaceChildren();
    try {
      const q = browseQuery();
      const path = `/api/library/browse?kind=${encodeURIComponent(kind)}&limit=40&offset=0${q ? `&query=${encodeURIComponent(q)}` : ''}`;
      const data = await api(path);
      const items = data.items || [];
      if (!items.length) {
        status.textContent = q ? 'No matches found.' : 'Library is empty or Plex is not linked.';
        return;
      }
      status.textContent = `${items.length} item${items.length === 1 ? '' : 's'}`;
      items.forEach((item) => {
        const li = document.createElement('li');
        li.className = 'library-row';
        if (item.art) {
          const img = document.createElement('img');
          img.className = 'library-thumb';
          img.alt = '';
          img.width = 44;
          img.height = 44;
          img.loading = 'lazy';
          img.src = item.art;
          li.appendChild(img);
        }
        const label = document.createElement('button');
        label.type = 'button';
        label.className = 'library-item-label';
        const subtitle = item.artist || (item.type === 'genre' ? 'Genre' : '');
        const title = document.createElement('span');
        title.className = 'library-item-title';
        title.textContent = item.title || 'Untitled';
        label.append(title);
        if (subtitle) {
          const sub = document.createElement('span');
          sub.className = 'library-item-sub';
          sub.textContent = subtitle;
          label.append(sub);
        }
        label.addEventListener('click', () => onItemActivate(item));
        li.append(label);
        if (item.rating_key && (kind === 'tracks' || item.type === 'track')) {
          const play = document.createElement('button');
          play.type = 'button';
          play.className = 'ghost-button btn-sm';
          play.textContent = 'Play';
          play.setAttribute('aria-label', `Play ${item.title || 'track'}`);
          play.addEventListener('click', (e) => {
            e.stopPropagation();
            playItem(item);
          });
          li.append(play);
        }
        list.appendChild(li);
      });
    } catch (err) {
      status.textContent = err.message || 'Could not load library';
    } finally {
      loading = false;
    }
  }

  function onItemActivate(item) {
    const type = item.type || kind.replace(/s$/, '');
    if (type === 'artist' || kind === 'artists') {
      filterArtist = item.title || '';
      filterAlbum = '';
      kind = 'albums';
      setKind('albums');
      return;
    }
    if (type === 'album' || kind === 'albums') {
      filterAlbum = item.title || '';
      kind = 'tracks';
      setKind('tracks');
      return;
    }
    if (item.rating_key) playItem(item);
  }

  async function playItem(item) {
    const speaker = getSelected();
    if (!speaker) {
      announce('Choose an enabled speaker on Player first');
      return;
    }
    try {
      const data = await api('/api/library/play', {
        method: 'POST',
        body: JSON.stringify({ rating_key: String(item.rating_key), speaker, mode: 'replace' }),
      });
      if (onPlayback) onPlayback(data);
      announce(`Playing ${item.title || 'selection'}`);
      location.hash = '#player';
    } catch (err) {
      announce(err.message || 'Could not start playback');
    }
  }

  $('librarySearch')?.addEventListener('input', (e) => {
    query = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      filterArtist = '';
      filterAlbum = '';
      renderBreadcrumb();
      loadBrowse();
    }, DEBOUNCE_MS);
  });

  document.querySelectorAll('[data-library-kind]').forEach((btn) => {
    btn.addEventListener('click', () => {
      filterArtist = '';
      filterAlbum = '';
      setKind(btn.getAttribute('data-library-kind') || 'artists');
    });
  });

  return {
    loadLibraryPage() {
      if ($('librarySearch') && !$('librarySearch').value && query) $('librarySearch').value = query;
      renderBreadcrumb();
      loadBrowse();
    },
    resetLibraryFilters() {
      query = '';
      filterArtist = '';
      filterAlbum = '';
      if ($('librarySearch')) $('librarySearch').value = '';
      kind = 'artists';
      setKind('artists');
    },
  };
}
