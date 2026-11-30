function esc(text) {
  const el = document.createElement('span');
  el.textContent = String(text ?? '');
  return el.innerHTML;
}

export function initScenes({ $, api, announce, getSpeakers }) {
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
    let html = `<span class="conn-meta scene-sync scene-sync--${esc(status)}">${esc(labels[status] || status)}</span>`;
    if (err) html += `<span class="conn-meta">${esc(err)}</span>`;
    return html;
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
      const meta = [];
      if (item.uses_optional_music_index) meta.push('Uses music index');
      if (item.requires_gemini) meta.push('Requires Gemini');
      if (!avail.available && avail.reason) meta.push(avail.reason);
      card.innerHTML = `
        <div class="conn-row">
          <div>
            <h3 class="conn-title">${esc(item.default_name)}</h3>
            <p class="conn-meta">${esc(item.description || '')}</p>
            <p class="conn-meta">${esc(meta.join(' · '))}</p>
            <p class="conn-meta">Availability: ${avail.available ? 'Ready' : esc(avail.reason || 'Unavailable')}</p>
            ${configured ? syncBadge(scene) : ''}
          </div>
          <div class="conn-actions scene-template-actions" data-template="${esc(item.template_key)}">
            <label class="mode-item">
              <input type="checkbox" class="scene-tpl-enable" ${enabled ? 'checked' : ''} ${canEnable ? '' : 'disabled'}>
              <span>Enabled</span>
            </label>
          </div>
        </div>
        <div class="picker-grid scene-tpl-fields" data-template="${esc(item.template_key)}"${configured || enabled ? '' : ' hidden'}>
          </div>
      `;
      const fields = card.querySelector('.scene-tpl-fields');
      const sceneName = scene?.name || item.default_name;
      const dest = scene?.destination_device_id || templatesPayload.builtin_config?.default_destination_device_id || '';
      const policy = scene?.safety_policy || templatesPayload.builtin_config?.default_safety_policy || 'idle_only';
      const dryRun = scene?.dry_run ?? templatesPayload.builtin_config?.default_dry_run ?? true;
      const overrideDest = Boolean(scene?.destination_override);
      fields.innerHTML = `
        <div>
          <label class="field-label">Scene name (spoken)</label>
          <input class="field-select scene-tpl-name" value="${esc(sceneName)}" maxlength="80" ${enabled ? '' : 'disabled'}>
        </div>
        <div>
          <label class="field-label">Destination</label>
          <select class="field-select scene-tpl-dest" ${enabled ? '' : 'disabled'}>
            ${speakerOptions(dest)}
          </select>
          <label class="mode-item"><input type="checkbox" class="scene-tpl-dest-override" ${overrideDest ? 'checked' : ''} ${enabled ? '' : 'disabled'}><span>Override default speaker</span></label>
        </div>
        <div>
          <label class="field-label">Playback policy</label>
          <select class="field-select scene-tpl-policy" ${enabled ? '' : 'disabled'}>
            <option value="idle_only" ${policy === 'idle_only' ? 'selected' : ''}>Idle only (default)</option>
            <option value="idle_or_plex_owned" ${policy === 'idle_or_plex_owned' ? 'selected' : ''}>Allow replacing bridge Plex playback</option>
          </select>
        </div>
        <div>
          <label class="mode-item"><input type="checkbox" class="scene-tpl-dryrun" ${dryRun ? 'checked' : ''} ${enabled ? '' : 'disabled'}><span>Dry-run (no playback)</span></label>
        </div>
        <div class="conn-actions">
          <button type="button" class="ghost-button scene-tpl-preview">Preview selection</button>
          <button type="button" class="accent-button scene-tpl-save">Save template</button>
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
            <p class="conn-meta">${esc(scene.selection_type || '')}</p>
            ${syncBadge(scene)}
          </div>
          <div class="conn-actions" data-scene-id="${esc(scene.scene_id)}">
            <label class="mode-item"><input type="checkbox" class="scene-custom-enabled" ${scene.enabled ? 'checked' : ''}><span>Enabled</span></label>
            <button type="button" class="ghost-button scene-custom-preview">Preview</button>
            <button type="button" class="ghost-button scene-custom-delete">Delete</button>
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
        const fields = btn.closest('.scene-tpl-fields');
        const key = fields?.dataset.template;
        if (!key) return;
        const enableInput = fields.closest('.scene-template-card')?.querySelector('.scene-tpl-enable');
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

    document.querySelectorAll('.scene-tpl-preview').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const fields = btn.closest('.scene-tpl-fields');
        const key = fields?.dataset.template;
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

  $('scenesCustomCreate')?.addEventListener('click', async () => {
    const name = $('scenesCustomName')?.value?.trim();
    const dest = $('scenesCustomDest')?.value;
    const sel = $('scenesCustomType')?.value || 'library_shuffle';
    if (!name || !dest) {
      announce('Name and destination are required');
      return;
    }
    try {
      await api('/api/scenes', {
        method: 'POST',
        body: JSON.stringify({
          name,
          destination_device_id: dest,
          selection_type: sel,
          selection_params: sel === 'library_shuffle' ? { max_tracks: 25 } : {},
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
