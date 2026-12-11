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

    $("#discoverDevices")?.addEventListener("click", async event => {
        event.preventDefault();
        const button = event.currentTarget;
        const original = button.innerHTML;
        button.innerHTML = `${SPINNER}Looking for devices...`;
        button.disabled = true;
        try {
            const response = await fetch("/api/socketio/devices");
            const data = await response.json().catch(() => ({}));
            if (data.success) location.reload(); else say(data.message || "Could not look for devices.", true);
        } catch { say("Cannot reach the server.", true); } finally { button.disabled = false; button.innerHTML = original; }
    });

    document.querySelectorAll(".device-rename-btn").forEach(button => {
        button.addEventListener("click", async event => {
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
                if (data.success) location.reload(); else say(data.message || "Could not rename the device.", true);
            } catch { say("Cannot reach the server.", true); }
        });
    });
})();
