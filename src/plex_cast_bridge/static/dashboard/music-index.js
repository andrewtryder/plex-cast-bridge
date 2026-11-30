export function initMusicIndex({ $, api, announce }) {
  let timer = null;
  async function refreshMusicIndex() {
    try {
      const data = await api('/api/music-index');
      $('indexEnabled').checked = data.settings.indexing_enabled;
      $('indexSchedule').value = data.settings.schedule;
      $('aiMixEnabled').checked = data.settings.ai_enabled;
      const scan = data.scan;
      const scanned = scan.scanned == null ? 0 : scan.scanned;
      $('indexStatus').textContent = `Status: ${scan.status || 'unknown'} · scanned ${scanned} · last successful scan: ${scan.completed_at || 'never'}${scan.error ? ' · ' + scan.error : ''}`;
      const counts = data.counts || {};
      const quality = data.quality || {};
      const n = (v) => (v == null ? 0 : v);
      const tracks = n(counts.tracks);
      $('indexQuality').textContent = `${tracks} tracks · ${n(counts.artists)} artists · ${n(counts.albums)} albums. Artist and album: ${n(quality.tracks_with_artist_and_album)}/${tracks} tracks; genres: ${n(quality.tracks_with_genres)}/${tracks}; moods: ${n(quality.tracks_with_moods)}/${tracks}; play counts: ${n(quality.tracks_with_play_count)}/${tracks}; albums with year: ${n(quality.albums_with_year)}/${n(counts.albums)}.`;
      clearTimeout(timer);
      if (scan.status === 'running') timer = setTimeout(refreshMusicIndex, 2000);
    } catch (err) { $('indexStatus').textContent = err.message || 'Index status unavailable'; }
  }
  $('indexSave').addEventListener('click', async () => {
    try {
      await api('/api/music-index/settings', {method: 'PATCH', body: JSON.stringify({indexing_enabled: $('indexEnabled').checked, schedule: $('indexSchedule').value, ai_enabled: $('aiMixEnabled').checked})});
      announce('Index settings saved');
      await refreshMusicIndex();
    } catch (err) { announce(err.message || 'Could not save settings'); }
  });
  $('indexStart').addEventListener('click', async () => {
    try { await api('/api/music-index/scan', {method: 'POST'}); await refreshMusicIndex(); }
    catch (err) { announce(err.message || 'Could not start scan'); }
  });
  $('indexCancel').addEventListener('click', async () => {
    try { await api('/api/music-index/cancel', {method: 'POST'}); await refreshMusicIndex(); }
    catch (err) { announce(err.message || 'Could not cancel scan'); }
  });
  return { refreshMusicIndex };
}
