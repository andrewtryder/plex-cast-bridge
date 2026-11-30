function esc(text) {
  const el = document.createElement('span');
  el.textContent = String(text ?? '');
  return el.innerHTML;
}

export function initScenes({ $, api, announce, getSpeakers, copyText }) {
  let templatesPayload = null;
  let customScenes = [];

  function ghExposedSpeakers() {
    return (getSpeakers() || []).filter(
      (s) => s.enabled && s.google_home_visible && !String(s.model || '').toLowerCase().includes('group'),
    );
  }

  function speakerOptions(selectedId) {
    const opts = ['<option value="">Select speaker…</option>'];
    for (const sp of ghExposedSpeakers()) {
      const id = sp.google_home_device_id || sp.id;
      const label = sp.google_home_name || sp.name || id;
      const sel = id === selectedId ? ' selected' : '';
      opts.push(`<option value="${esc(id)}"${sel}>${esc(label)}</option>`);
    }
    return opts.join('');
  }

  function availabilityBadge(item) {
    const avail = item.availability || {};
    if (avail.available) return '<span class="scene-badge scene-badge--ready">Ready</span>';
    if (item.requires_gemini) return '<span class="scene-badge scene-badge--warn">Needs Gemini</span>';
    if (item.uses_optional_music_index) return '<span class="scene-badge scene-badge--warn">Needs Music Index</span>';
    return `<span class="scene-badge scene-badge--warn">${esc(avail.reason || 'Unavailable')}</span>`;
  }

  function syncBadge(scene) {
    const status = scene?.sync_status || 'unknown';
    const err = scene?.last_sync_error;
    const labels = {
      synced: 'Synced',
      pending: 'Pending sync',
      failed: 'Sync failed',
      not_exposed: 'Hidden from Google Home',
      deleted: 'Deleted',
    };
    const tone = status === 'synced' ? 'ready' : status === 'failed' ? 'err' : 'warn';
    let html = `<span class="scene-badge scene-badge--${tone} scene-sync scene-sync--${esc(status)}">${esc(labels[status] || status)}</span>`;
    if (err) html += `<span class="conn-meta">${esc(err)}</span>`;
    return html;
  }

  function triggerPhraseRow(name) {
    const phrase = `Hey Google, activate ${name}`;
    return `
      <div class="scene-trigger-row">
        <span class="scene-trigger-phrase">“${esc(phrase)}”</span>
        <button type="button" class="ghost-button btn-sm scene-copy-phrase" data-copy="${esc(phrase)}">Copy</button>
      </div>
      <p class="conn-meta">This phrase starts the named mix for this scene — not arbitrary spoken artist requests.</p>
    `;
  }

  function renderTemplates() {
    const host = $('scenesTemplateList');
    if (!host || !templatesPayload) return;
    const items = templatesPayload.templates || [];
    host.replaceChildren();
    items.forEach((item) => {
      const card = document.createElement('article');
      card.className = 'conn-card scene-template-card';
      const scene = item.scene;
      const configured = Boolean(item.configured);
      const enabled = Boolean(item.effective_enabled);
      const avail = item.availability || {};
      const canEnable = avail.available && ghExposedSpeakers().length > 0;
      card.innerHTML = `
        <div class="conn-row">
          <div>
            <h3 class="conn-title">${esc(item.default_name)}</h3>
            <p class="conn-meta">${esc(item.description || '')}</p>
            <div class="scene-badges">
              ${availabilityBadge(item)}
              ${configured ? syncBadge(scene) : '<span class="scene-badge">Google Home: not configured</span>'}
            </div>
            ${enabled || configured ? triggerPhraseRow(scene?.name || item.default_name) : ''}
          </div>
          <div class="conn-actions scene-template-actions" data-template="${esc(item.template_key)}">
            <div style="display:flex;align-items:center;gap:8px">
              <span class="conn-meta">Enabled</span>
              <label class="switch" title="Enable scene">
                <input type="checkbox" class="scene-tpl-enable" role="switch" ${enabled ? 'checked' : ''} ${canEnable ? '' : 'disabled'} aria-label="Enable ${esc(item.default_name)}">
              </label>
            </div>
          </div>
        </div>
        <details class="scene-customize scene-tpl-fields" data-template="${esc(item.template_key)}"${configured || enabled ? '' : ' hidden'}>
          <summary>Customize</summary>
          <div class="picker-grid form-grid" style="margin-top:12px"></div>
        </details>
      `;
      const fields = card.querySelector('.scene-tpl-fields .picker-grid') || card.querySelector('.scene-tpl-fields');
      const fieldsWrap = card.querySelector('.scene-tpl-fields .picker-grid') || fields;
      const sceneName = scene?.name || item.default_name;
      const dest = scene?.destination_device_id || templatesPayload.builtin_config?.default_destination_device_id || '';
      const policy = scene?.safety_policy || templatesPayload.builtin_config?.default_safety_policy || 'idle_only';
      const dryRun = scene?.dry_run ?? templatesPayload.builtin_config?.default_dry_run ?? true;
      const overrideDest = Boolean(scene?.destination_override);
      fieldsWrap.innerHTML = `
        <div>
          <label class="field-label">Scene name (spoken)</label>
          <input class="field-select scene-tpl-name" value="${esc(sceneName)}" maxlength="80" ${enabled ? '' : 'disabled'}>
        </div>
        <div>
          <label class="field-label">Destination override</label>
          <select class="field-select scene-tpl-dest" ${enabled ? '' : 'disabled'}>${speakerOptions(dest)}</select>
          <label class="checkbox-row"><input type="checkbox" class="scene-tpl-dest-override" ${overrideDest ? 'checked' : ''} ${enabled ? '' : 'disabled'}><span>Override default speaker</span></label>
        </div>
        <div>
          <label class="field-label">Playback policy</label>
          <select class="field-select scene-tpl-policy" ${enabled ? '' : 'disabled'}>
            <option value="idle_only" ${policy === 'idle_only' ? 'selected' : ''}>Idle only (default)</option>
            <option value="idle_or_plex_owned" ${policy === 'idle_or_plex_owned' ? 'selected' : ''}>Allow replacing active Plex playback</option>
          </select>
          <label class="checkbox-row" style="margin-top:8px"><input type="checkbox" class="scene-tpl-dryrun" role="switch" ${dryRun ? 'checked' : ''} ${enabled ? '' : 'disabled'}><span>Dry-run (no Cast playback)</span></label>
        </div>
        <div class="conn-actions">
          <button type="button" class="ghost-button btn-sm scene-tpl-preview">Dry-run test</button>
          <button type="button" class="accent-button btn-sm scene-tpl-save">Save template</button>
        </div>
        <p class="conn-meta scene-tpl-preview-out" role="status" aria-live="polite"></p>
      `;
      const syncRow = card.querySelector('.scene-tpl-fields');
      if (!configured && enabled) syncRow.hidden = false;
      host.appendChild(card);
    });
    bindTemplateEvents();
  }

  function renderCustomScenes() {
    const host = $('scenesCustomList');
    if (!host) return;
    host.replaceChildren();
    if (!customScenes.length) {
      host.innerHTML = '<p class="conn-meta">No custom scenes yet.</p>';
      return;
    }
    customScenes.forEach((scene) => {
      const row = document.createElement('article');
      row.className = 'conn-card';
      row.innerHTML = `
        <div class="conn-row">
          <div>
            <h3 class="conn-title">${esc(scene.name)}</h3>
            <div class="scene-badges">${syncBadge(scene)}</div>
            ${scene.enabled ? triggerPhraseRow(scene.name) : ''}
          </div>
          <div class="conn-actions" data-scene-id="${esc(scene.scene_id)}">
            <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
              <span class="conn-meta">Enabled</span>
              <label class="switch"><input type="checkbox" class="scene-custom-enabled" role="switch" ${scene.enabled ? 'checked' : ''} aria-label="Enable ${esc(scene.name)}"></label>
            </div>
            <div class="row-actions">
              <button type="button" class="ghost-button btn-sm scene-custom-preview">Dry-run test</button>
              <button type="button" class="ghost-button btn-sm scene-custom-delete">Delete</button>
            </div>
          </div>
        </div>
        <p class="conn-meta scene-custom-preview-out" role="status"></p>
      `;
      host.appendChild(row);
    });
    bindCustomEvents();
  }

  function renderGlobalControls() {
    const cfg = templatesPayload?.builtin_config || {};
    const globalEnabled = $('scenesGlobalEnable');
    const dest = $('scenesDefaultDest');
    const customDest = $('scenesCustomDest');
    const policy = $('scenesDefaultPolicy');
    const dryRun = $('scenesDefaultDryRun');
    const syncMeta = $('scenesSyncMeta');
    if (globalEnabled) globalEnabled.checked = Boolean(cfg.enabled);
    const destHtml = speakerOptions(cfg.default_destination_device_id || '');
    if (dest) dest.innerHTML = destHtml;
    if (customDest) customDest.innerHTML = destHtml;
    if (policy) policy.value = cfg.default_safety_policy || 'idle_only';
    if (dryRun) dryRun.checked = Boolean(cfg.default_dry_run);
    if (syncMeta && templatesPayload?.google_home_sync) {
      const s = templatesPayload.google_home_sync;
      syncMeta.textContent = `Google Home sync: ${s.state || 'unknown'}${s.detail ? ` · ${s.detail}` : ''}`;
    }
    const phrase = $('scenesVoicePhrase');
    if (phrase) {
      phrase.innerHTML = `
        <p class="conn-meta"><strong>Verified:</strong> “Hey Google, activate Amber Mode.” (direct Scene, no Routine)</p>
        <p class="conn-meta"><strong>Try with explicit “scene” wording:</strong> “Hey Google, activate the Plex Discovery scene.” (mark verified only after you test it)</p>
        <p class="conn-meta">Optional Routines can map phrases like “play Plex Radio”; they are not required when direct activation works.</p>
      `;
    }
  }

  async function loadScenesPage() {
    try {
      templatesPayload = await api('/api/scenes/templates');
      const custom = await api('/api/scenes?kind=custom');
      customScenes = custom?.scenes || [];
      renderGlobalControls();
      renderTemplates();
      renderCustomScenes();
    } catch (err) {
      announce(err.message || 'Could not load Voice Scenes');
    }
  }

  async function saveGlobal() {
    const body = {
      enabled: Boolean($('scenesGlobalEnable')?.checked),
      default_destination_device_id: $('scenesDefaultDest')?.value || null,
      default_safety_policy: $('scenesDefaultPolicy')?.value || 'idle_only',
      default_dry_run: Boolean($('scenesDefaultDryRun')?.checked),
    };
    if (!body.default_destination_device_id) {
      announce('Choose a default speaker before enabling built-in scenes');
      return;
    }
    try {
      templatesPayload = await api('/api/scenes/templates', { method: 'PUT', body: JSON.stringify(body) });
      announce('Voice Scenes settings saved');
      renderGlobalControls();
      renderTemplates();
    } catch (err) {
      announce(err.message || 'Could not save settings');
    }
  }

  function bindTemplateEvents() {
    document.querySelectorAll('.scene-tpl-enable').forEach((input) => {
      input.addEventListener('change', async (ev) => {
        const card = ev.target.closest('.scene-template-card');
        const key = card?.querySelector('.scene-template-actions')?.dataset.template;
        if (!key) return;
        const fields = card.querySelector('.scene-tpl-fields');
        if (fields) fields.hidden = !ev.target.checked;
        if (!ev.target.checked) {
          try {
            templatesPayload = await api('/api/scenes/templates', {
              method: 'PUT',
              body: JSON.stringify({ templates: { [key]: { enabled: false } } }),
            });
            renderTemplates();
          } catch (err) {
            announce(err.message || 'Could not disable template');
          }
        }
      });
    });

    document.querySelectorAll('.scene-tpl-save').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const card = btn.closest('.scene-template-card');
        const fields = card?.querySelector('.picker-grid');
        const key = card?.querySelector('.scene-tpl-fields')?.dataset.template;
        if (!key || !fields) return;
        const enableInput = card?.querySelector('.scene-tpl-enable');
        const patch = {
          enabled: Boolean(enableInput?.checked),
          name: fields.querySelector('.scene-tpl-name')?.value?.trim(),
          safety_policy: fields.querySelector('.scene-tpl-policy')?.value,
          dry_run: Boolean(fields.querySelector('.scene-tpl-dryrun')?.checked),
        };
        const dest = fields.querySelector('.scene-tpl-dest')?.value;
        const override = Boolean(fields.querySelector('.scene-tpl-dest-override')?.checked);
        if (override && dest) patch.destination_device_id = dest;
        else patch.use_default_destination = true;
        try {
          templatesPayload = await api('/api/scenes/templates', {
            method: 'PUT',
            body: JSON.stringify({ templates: { [key]: patch } }),
          });
          announce('Template saved');
          renderGlobalControls();
          renderTemplates();
        } catch (err) {
          announce(err.message || 'Could not save template');
        }
      });
    });

    document.querySelectorAll('.scene-copy-phrase').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          await copyText(btn.getAttribute('data-copy'));
          announce('Phrase copied');
        } catch (err) {
          announce(err.message || 'Could not copy');
        }
      });
    });

    document.querySelectorAll('.scene-tpl-preview').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const card = btn.closest('.scene-template-card');
        const fields = card?.querySelector('.picker-grid');
        const key = card?.querySelector('.scene-tpl-fields')?.dataset.template;
        const out = fields?.querySelector('.scene-tpl-preview-out');
        if (!key || !out) return;
        out.textContent = 'Resolving…';
        try {
          const data = await api(`/api/scenes/templates/${encodeURIComponent(key)}/test`, { method: 'POST', body: '{}' });
          if (!data.available) {
            out.textContent = data.reason || 'Selection unavailable';
            return;
          }
          const titles = (data.tracks || []).map((t) => `${t.artist || '?'} — ${t.title || '?'}`).join('; ');
          out.textContent = `${data.track_count || 0} tracks (dry-run): ${titles || '—'}`;
        } catch (err) {
          out.textContent = err.message || 'Preview failed';
        }
      });
    });
  }

  function bindCustomEvents() {
    document.querySelectorAll('.scene-custom-delete').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const id = btn.closest('.conn-actions')?.dataset.sceneId;
        if (!id || !window.confirm('Delete this custom scene?')) return;
        try {
          await api(`/api/scenes/${encodeURIComponent(id)}`, { method: 'DELETE' });
          announce('Scene deleted');
          await loadScenesPage();
        } catch (err) {
          announce(err.message || 'Delete failed');
        }
      });
    });
    document.querySelectorAll('.scene-custom-preview').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const id = btn.closest('.conn-actions')?.dataset.sceneId;
        const out = btn.closest('.conn-card')?.querySelector('.scene-custom-preview-out');
        if (!id || !out) return;
        out.textContent = 'Resolving…';
        try {
          const data = await api(`/api/scenes/${encodeURIComponent(id)}/test`, { method: 'POST' });
          out.textContent = `${data.track_count || 0} tracks (dry-run)`;
        } catch (err) {
          out.textContent = err.message || 'Preview failed';
        }
      });
    });
    document.querySelectorAll('.scene-custom-enabled').forEach((input) => {
      input.addEventListener('change', async (ev) => {
        const id = ev.target.closest('.conn-actions')?.dataset.sceneId;
        if (!id) return;
        try {
          await api(`/api/scenes/${encodeURIComponent(id)}`, {
            method: 'PATCH',
            body: JSON.stringify({ enabled: Boolean(ev.target.checked) }),
          });
        } catch (err) {
          announce(err.message || 'Could not update scene');
          ev.target.checked = !ev.target.checked;
        }
      });
    });
  }

  $('scenesSaveGlobal')?.addEventListener('click', () => saveGlobal());
  $('scenesRefresh')?.addEventListener('click', () => loadScenesPage());

  $('scenesCustomType')?.addEventListener('change', () => {
    const artist = $('scenesCustomArtist');
    if (!artist) return;
    artist.hidden = $('scenesCustomType').value !== 'preferred_artist';
  });

  $('scenesCustomCreate')?.addEventListener('click', async () => {
    const name = $('scenesCustomName')?.value?.trim();
    const dest = $('scenesCustomDest')?.value;
    const sel = $('scenesCustomType')?.value || 'library_shuffle';
    const artistName = $('scenesCustomArtist')?.value?.trim() || '';
    if (!name || !dest) {
      announce('Name and destination are required');
      return;
    }
    if (sel === 'preferred_artist' && !artistName) {
      announce('Enter a preferred artist name');
      return;
    }
    try {
      await api('/api/scenes', {
        method: 'POST',
        body: JSON.stringify({
          name,
          destination_device_id: dest,
          selection_type: sel,
          selection_params: sel === 'library_shuffle' ? { max_tracks: 25 } : { artist: artistName, max_tracks: 25 },
          enabled: true,
          google_home_visible: true,
          safety_policy: 'idle_only',
          dry_run: true,
        }),
      });
      $('scenesCustomName').value = '';
      announce('Custom scene created (dry-run)');
      await loadScenesPage();
    } catch (err) {
      announce(err.message || 'Could not create scene');
    }
  });

  return { loadScenesPage };
}
