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
