const selection = document.querySelector("#analysis-selection");
if (selection) {
    const button = selection.querySelector("button");
    const checkboxes = document.querySelectorAll('input[form="analysis-selection"]');
    const sync = () => {
        button.disabled = !Array.from(checkboxes).some((checkbox) => checkbox.checked);
    };
    checkboxes.forEach((checkbox) => checkbox.addEventListener("change", sync));
    sync();
}

const player = document.querySelector("#player");
if (player) {
    document.querySelectorAll("[data-seek]").forEach((link) => {
        link.addEventListener("click", (event) => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            const time = Number(link.dataset.seek) / 1000;
            player.currentTime = time;
            player.play().catch(() => {});
            document.querySelectorAll(".chapter[aria-current]").forEach((item) => item.removeAttribute("aria-current"));
            link.closest(".chapter").setAttribute("aria-current", "true");
            history.replaceState(null, "", link.href);
        });
    });
}
