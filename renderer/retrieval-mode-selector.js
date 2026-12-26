window.retrievalModeSelector = (() => {
  const selector = document.querySelector("#retrieval-mode-select");
  const researchNotice = document.querySelector("#research-notice");
  const toolModes = ["adaptive", "deep"];
  let selectedModel = null;
  let restoredLimit = null;
  let resetConversation = () => {};

  function bind(dependencies) {
    resetConversation = dependencies.resetConversation;
    selector.addEventListener("change", () => {
      restoredLimit = null;
      updateAvailability();
      resetConversation("novým režimem vyhledávání");
    });
  }

  function applyModel(model = {}) {
    const changed = !selectedModel || selectedModel.model !== model.model
      || selectedModel.providerId !== model.providerId
      || selectedModel.supportsArchiveTools !== model.supportsArchiveTools;
    selectedModel = { ...model };
    if (changed) release();
    else updateAvailability();
  }

  function getSelection() {
    return {
      retrievalMode: selector.value,
      evidenceCharacterLimit: toolModes.includes(selector.value)
        ? restoredLimit || selectedModel?.evidenceCharacterLimit || 24000 : null,
    };
  }

  function restore(retrievalMode, evidenceCharacterLimit) {
    selector.value = retrievalMode || "deterministic";
    restoredLimit = evidenceCharacterLimit;
    updateAvailability();
    return selector.value === "deterministic"
      || Boolean(toolModes.includes(selector.value) && selectedModel?.supportsArchiveTools);
  }

  function release() {
    restoredLimit = null;
    selector.value = selectedModel?.supportsArchiveTools ? "adaptive" : "deterministic";
    updateAvailability();
  }

  function updateAvailability() {
    for (const mode of toolModes) {
      selector.querySelector(`option[value='${mode}']`).disabled = !selectedModel?.supportsArchiveTools;
    }
    researchNotice.classList.toggle("hidden", selector.value !== "deep");
    selector.title = selectedModel?.supportsArchiveTools
      ? "Způsob práce s archivem"
      : "Vybraný model nepodporuje archivní nástroje";
  }

  return { applyModel, bind, getSelection, release, restore };
})();
