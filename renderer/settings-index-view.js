window.settingsIndexView = (() => {
  function render(embeddings) {
    const activeId = embeddings.active_embedding_index_id;
    const rows = embeddings.indexes.map(
      (index) => createIndexRow(index, activeId),
    );
    document.querySelector("#embedding-index-list").replaceChildren(...rows);
  }

  function createIndexRow(index, activeId) {
    const chunkCount = index.summary_ready === false ? "—" : index.chunk_count;
    const label = `${index.model} · ${index.dimensions}D · ${chunkCount} chunků`;
    const row = createSettingsRow(index.name, `${label} · ${index.status}`);
    appendIndexSummaryState(row, index);
    row.append(createAutoSyncToggle(index));
    appendIndexActions(row, index, activeId);
    if (index.last_error && !index.active_job_id) {
      row.append(createDetail(index.last_error, "error-detail"));
    }
    return row;
  }

  function createAutoSyncToggle(index) {
    const toggle = document.createElement("label");
    const checkbox = document.createElement("input");
    toggle.className = "compact-toggle";
    checkbox.type = "checkbox";
    checkbox.checked = index.auto_sync;
    checkbox.addEventListener("change", () => window.settingsEntityActions.updateAutoSync(index, checkbox));
    toggle.append(checkbox, document.createTextNode(" Auto-sync"));
    return toggle;
  }

  function appendIndexActions(row, index, activeId) {
    if (index.embedding_index_id !== activeId && index.status === "ready") {
      const activateButton = actionButton(
        "Aktivovat", () => window.settingsEntityActions.activateIndex(index.embedding_index_id, activateButton),
      );
      row.append(activateButton);
    } else if (index.embedding_index_id === activeId) {
      row.classList.add("active-settings-row");
    }
    if (index.summary_ready !== false && index.pending_message_count && !index.active_job_id) {
      const syncButton = actionButton(
        `Sync ${index.pending_message_count}`, () => window.settingsEntityActions.syncIndex(index, syncButton),
      );
      row.append(syncButton);
    }
    if (!index.active_job_id) {
      const rebuildButton = actionButton(
        "Rebuild", () => window.settingsEntityActions.rebuildIndex(index, rebuildButton),
      );
      row.append(rebuildButton);
    }
    if (index.embedding_index_id !== activeId) {
      const deleteButton = actionButton(
        "Smazat", () => window.settingsEntityActions.removeIndex(index, deleteButton), "danger-link",
      );
      row.append(deleteButton);
    }
  }

  function appendIndexSummaryState(row, index) {
    if (index.summary_ready === false) {
      row.append(createDetail("Připravuji souhrn…"));
    } else if (index.summary_error) {
      row.append(createDetail("Obnova souhrnu selhala. Zkuste ji spustit znovu.", "error-detail"));
    } else if (index.summary_refreshing || index.summary_is_stale) {
      row.append(createDetail("Souhrn se aktualizuje…"));
    }
  }

  return { render };
})();
