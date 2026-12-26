window.researchView = (() => {
  const sectionTitles = {
    cs: { event: "Časová osa", outcome: "Výsledek", conflict: "Rozpory", inference: "Úsudky modelu" },
    en: { event: "Timeline", outcome: "Outcome", conflict: "Conflicts", inference: "Model inferences" },
  };

  function createAnswer(text, sources, research) {
    const bubble = element("div", "chat-bubble");
    const references = new Map(sources.filter((source) => source.evidence_id)
      .map((source) => [source.evidence_id, source]));
    const citation = (id) => createCitation(id, sources, references.get(id));
    if (!research?.items?.length) {
      appendText(bubble, text, citation);
      return bubble;
    }
    const language = research.language === "en" ? "en" : "cs";
    bubble.lang = language;
    bubble.classList.add("research-report");
    if (research.incomplete) {
      bubble.append(element("p", "research-incomplete", language === "en"
        ? "Incomplete reconstruction. Further claims lack evidence."
        : "Rekonstrukce je neúplná. Další závěry nelze doložit."));
    }
    for (const [kind, title] of Object.entries(sectionTitles[language])) {
      const items = research.items.filter((item) => item.kind === kind);
      if (items.length) bubble.append(createSection(kind, title, items, citation, language));
    }
    return bubble;
  }

  function createSection(kind, title, items, citation, language) {
    const section = element("section", `research-section research-${kind}`);
    const list = element(kind === "event" ? "ol" : "ul", "research-list");
    for (const item of items) {
      const row = element("li", "research-item");
      if (kind === "event") row.append(createAttribution(item, language));
      const claim = element("p", "research-claim", item.text);
      for (const id of item.evidence_ids) {
        claim.append(document.createTextNode(" "), citation(id));
      }
      row.append(claim);
      list.append(row);
    }
    section.append(element("h3", "research-title", title), list);
    return section;
  }

  function createAttribution(item, language) {
    const attribution = element("div", "research-attribution");
    const date = item.timestamp ? new Date(item.timestamp) : null;
    if (date && Number.isFinite(date.getTime())) {
      const time = element("time", "research-time", date.toLocaleString(
        language === "cs" ? "cs-CZ" : "en", { dateStyle: "medium", timeStyle: "short" },
      ));
      time.dateTime = item.timestamp;
      time.title = item.timestamp;
      attribution.append(time);
    }
    if (item.author) attribution.append(element("span", "research-author", item.author));
    return attribution;
  }

  function appendText(bubble, text, citation) {
    const parts = text.split(/(\[E\d+\])/g);
    parts.forEach((part, index) => {
      bubble.append(index % 2 ? citation(part.slice(1, -1)) : document.createTextNode(part));
    });
  }

  function createCitation(id, sources, source) {
    if (!source) return document.createTextNode(`[${id}]`);
    const button = element("button", "evidence-citation", `[${id}]`);
    button.type = "button";
    button.title = [id, source.author, source.channel].filter(Boolean).join(" · ");
    button.setAttribute("aria-label", `Zobrazit zprávu ${button.title}`);
    button.addEventListener("click", () => {
      window.contextPanel.showSources(sources);
      window.contextDetailModal.open(id);
    });
    return button;
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  return { createAnswer };
})();
