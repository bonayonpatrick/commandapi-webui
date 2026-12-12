// Navbar "Connection" modal: switching transport, editing the Socket.IO address, renaming and
// (re)discovering Socket.IO devices. Kept separate from app.js, which every page's own logic uses.

(() => {
    const settingsStatus = $("#settingsStatus");
    const say = (message, isError = false) => {
        if (!settingsStatus) return;
        settingsStatus.textContent = message;
        settingsStatus.classList.toggle("text-danger", isError);
    };

    /** Posts to /api/settings and reloads the current page on success, so the navbar reflects the new state. */
    async function saveSettings(partial, busyMessage) {
        say(busyMessage);
        try {
            const response = await fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(partial) });
            const data = await response.json().catch(() => ({}));
            if (!data.success) { say(data.message || "That did not work.", true); return false; }
            location.reload();
            return true;
        } catch { say("Cannot reach the server.", true); return false; }
    }

    document.querySelectorAll('input[name="transport"]').forEach(radio => {
        radio.addEventListener("change", event => {
            if (event.target.checked) saveSettings({ mode: event.target.value }, "Switching...");
        });
    });

    const addressInput = $("#socketioAddress");
    $("#saveAddress")?.addEventListener("click", () => {
        if (!addressInput.value.trim()) { say("Please enter an address.", true); return; }
        saveSettings({ address: addressInput.value.trim() }, "Connecting...");
    });

    const tokenInput = $("#socketioToken");
    $("#saveToken")?.addEventListener("click", () => {
        saveSettings({ token: tokenInput.value.trim() }, "Connecting...");
    });
    tokenInput?.addEventListener("keydown", event => { if (event.key === "Enter") $("#saveToken").click(); });

    // ---------- Device list: updated live, without reloading the page ----------
    // The server echoes every 10 s on its own. The browser only reads the server's list (cheap, never waits),
    // so a phone shows up within a couple of seconds of answering.
    const menu = $("#deviceMenu"), divider = $("#deviceDivider"), discoverButton = $("#discoverDevices");
    const PAGE = document.body.dataset.page;
    let shown = JSON.stringify([...menu.querySelectorAll(".device-menu-row")].map(row => [row.querySelector(".device-rename-btn")?.dataset.id, row.querySelector(".dropdown-item").textContent.trim()]));

    const PENCIL = '<svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor" aria-hidden="true"><path d="M12.146.146a.5.5 0 0 1 .708 0l3 3a.5.5 0 0 1 0 .708l-10 10a.5.5 0 0 1-.168.11l-5 2a.5.5 0 0 1-.65-.65l2-5a.5.5 0 0 1 .11-.168zM11.207 2.5 13.5 4.793 14.793 3.5 12.5 1.207zm1.586 3L10.5 3.207 4 9.707V10h.5a.5.5 0 0 1 .5.5v.5h.5a.5.5 0 0 1 .5.5v.5h.293zm-9.761 5.175-.106.106-1.528 3.821 3.821-1.528.106-.106A.5.5 0 0 1 5 12.5V12h-.5a.5.5 0 0 1-.5-.5V11h-.5a.5.5 0 0 1-.468-.325"/></svg>';

    function renderDevices(devices) {
        const signature = JSON.stringify(devices.map(device => [device.id, device.name]));
        if (signature === shown) return;
        shown = signature;
        // A page opened while no phone was there has nothing to talk to: load it again as soon as one shows up.
        if (!DEVICE && devices.length) { location.reload(); return; }
        menu.querySelectorAll(".device-menu-row").forEach(row => row.remove());
        for (const device of devices) {
            const row = document.createElement("li");
            row.className = "device-menu-row" + (device.id === DEVICE ? " active" : "");
            const link = document.createElement("a");
            link.className = "dropdown-item";
            link.href = `/${PAGE}?device=${encodeURIComponent(device.id)}`;
            link.textContent = device.name;
            if (device.id === DEVICE) link.setAttribute("aria-current", "page");
            const rename = document.createElement("button");
            Object.assign(rename, { type: "button", className: "device-rename-btn", title: "Rename", innerHTML: PENCIL });
            rename.setAttribute("aria-label", "Rename");
            rename.dataset.id = device.id;
            rename.dataset.name = device.name;
            row.append(link, rename);
            menu.insertBefore(row, divider);
        }
        divider.hidden = devices.length === 0;  // no line above "Discover devices" when there is nothing above it
    }

    /** Reads the server's list; with ping, the server also broadcasts an echo first. Never waits for the phones. */
    async function refreshDevices(ping = false) {
        try {
            const response = await fetch(`/api/socketio/devices${ping ? "?ping=1" : ""}`, { cache: "no-store" });
            const data = await response.json().catch(() => ({}));
            if (data.success) { renderDevices(data.devices); return true; }
            if (ping) say(data.message || "Could not look for devices.", true);
        } catch { if (ping) say("Cannot reach the server.", true); }
        return false;
    }

    if (discoverButton) {
        // Read the list the server keeps up to date, as often as the server itself looks for devices (config.DISCOVERY_INTERVAL).
        const interval = (Number(document.body.dataset.discoveryInterval) || 10) * 1000;
        setInterval(() => { if (!document.hidden) refreshDevices(); }, interval);

        discoverButton.addEventListener("click", async event => {
            event.preventDefault();
            const original = discoverButton.innerHTML;
            discoverButton.innerHTML = `${SPINNER}Looking for devices...`;
            discoverButton.disabled = true;
            await refreshDevices(true);  // sends the echo and returns right away
            // Phones answer within a moment: look again a few times instead of making anyone wait.
            for (let i = 0; i < 3; i++) { await new Promise(done => setTimeout(done, 1000)); await refreshDevices(); }
            discoverButton.disabled = false;
            discoverButton.innerHTML = original;
        });
    }

    // One listener for every rename button, including the ones added when the list updates.
    menu?.addEventListener("click", async event => {
        const button = event.target.closest(".device-rename-btn");
        if (!button) return;
        event.preventDefault();
        event.stopPropagation();
        const id = button.dataset.id;
        const current = button.dataset.name;
        const name = prompt("Name for this device:", current === id ? "" : current);
        if (name === null) return;
        try {
            const response = await fetch(`/api/socketio/devices/${encodeURIComponent(id)}/name`, {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }),
            });
            const data = await response.json().catch(() => ({}));
            if (data.success) { await refreshDevices(); if (id === DEVICE) location.reload(); } else say(data.message || "Could not rename the device.", true);
        } catch { say("Cannot reach the server.", true); }
    });
})();
