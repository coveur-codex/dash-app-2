const selection = document.querySelector("#analysis-selection");
if (selection) {
    const button = selection.querySelector('button[name="scope"][value="selected"]');
    const checkboxes = document.querySelectorAll('input[form="analysis-selection"]');
    const sync = () => {
        button.disabled = !Array.from(checkboxes).some((checkbox) => checkbox.checked);
    };
    checkboxes.forEach((checkbox) => checkbox.addEventListener("change", sync));
    selection.addEventListener("submit", (event) => {
        if (event.submitter?.value === "all" && !confirm(event.submitter.textContent.trim() +
            "? Bereits analysierte Videos werden erneut verarbeitet.")) event.preventDefault();
    });
    sync();
}

const player = document.querySelector("#player");
if (player) {
    document.querySelectorAll("[data-color]").forEach((link) => {
        link.addEventListener("click", (event) => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            if (link.classList.contains("primary")) return;
            const next = new URL(link.href);
            const source = new URL(player.src);
            source.search = next.searchParams.get("farbe") === "sdr" ? "?farbe=sdr" : "";
            const resume = !player.paused;
            if (player.readyState || player.currentTime > 0) source.hash = "t=" + player.currentTime;
            player.src = source.href;
            if (resume) player.play().catch(() => {});
            document.querySelectorAll("[data-color]").forEach((item) => item.classList.toggle("primary", item === link));
            const url = new URL(location.href);
            url.searchParams.set("farbe", next.searchParams.get("farbe"));
            history.replaceState(null, "", url);
        });
    });
    document.querySelectorAll("[data-seek]").forEach((link) => {
        link.addEventListener("click", (event) => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            const time = Number(link.dataset.seek) / 1000;
            player.currentTime = time;
            player.play().catch(() => {});
            document.querySelectorAll(".chapter[aria-current]").forEach((item) => item.removeAttribute("aria-current"));
            link.closest(".chapter")?.setAttribute("aria-current", "true");
            if (link.closest(".chapter")) {
                const url = new URL(link.href);
                url.searchParams.set("farbe", new URL(player.src).searchParams.get("farbe") || "original");
                history.replaceState(null, "", url);
            }
        });
    });
}

// Match by playback time, since two runs can have different chapter boundaries.
if (player && document.querySelector(".comparison")) {
    const columns = Array.from(document.querySelectorAll(".chapter-scroll"), (list) => ({
        list,
        entries: Array.from(list.querySelectorAll(".chapter"), (card) => ({
            card, start: Number(card.querySelector("[data-seek]").dataset.seek), end: Number(card.dataset.end),
        })),
    }));
    const alignChapters = () => {
        const ms = Math.round(player.currentTime * 1000);
        for (const {list, entries} of columns) {
            const match = entries.find(({start, end}) => start <= ms && ms < end)?.card;
            const previous = list.querySelector('[aria-current="true"]');
            if (previous === match) continue;
            previous?.removeAttribute("aria-current");
            if (!match) continue;
            match.setAttribute("aria-current", "true");
            const offset = match.getBoundingClientRect().top - list.getBoundingClientRect().top;
            if (offset < 0 || offset + match.offsetHeight > list.clientHeight) list.scrollTop += offset;
        }
    };
    player.addEventListener("timeupdate", alignChapters);
    player.addEventListener("seeked", alignChapters);
    player.addEventListener("loadedmetadata", alignChapters);
}

const versions = document.querySelector(".versions");
if (versions?.elements.vergleich) {
    const {analyse, vergleich} = versions.elements;
    const updateChoices = () => {
        if (analyse.value === vergleich.value) vergleich.value = "";
        for (const option of vergleich.options) option.disabled = option.value === analyse.value;
    };
    analyse.addEventListener("change", updateChoices);
    updateChoices();
}
