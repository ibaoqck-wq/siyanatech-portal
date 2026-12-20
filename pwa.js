'use strict';

if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
        // Installation is optional. Ordinary online operation remains available.
        navigator.serviceWorker.register('/sw.js', {scope: '/', updateViaCache: 'none'}).catch(() => {});
    }, {once: true});
}

const installationButtons = [
    document.getElementById('install-portal'),
    document.getElementById('install-portal-app')
].filter(Boolean);
let installationPrompt;

function setInstallMessage(arabic, english) {
    const value = document.documentElement.lang === 'en' ? english : arabic;
    for (const id of ['install-status', 'install-status-app']) {
        const status = document.getElementById(id);
        if (status) status.textContent = value;
    }
}

window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault();
    installationPrompt = event;
    for (const button of installationButtons) button.hidden = false;
});

for (const button of installationButtons) {
    button.addEventListener('click', async () => {
        const prompt = installationPrompt;
        if (!prompt) return;
        installationPrompt = undefined;
        for (const item of installationButtons) item.hidden = true;
        try {
            await prompt.prompt();
        } catch (_) {
            setInstallMessage('يمكنك التثبيت من قائمة المتصفح.', 'Install from the browser menu.');
        }
    });
}

window.addEventListener('appinstalled', () => {
    installationPrompt = undefined;
    for (const button of installationButtons) button.hidden = true;
    setInstallMessage('ثُبّتت البوابة.', 'The portal was installed.');
});
