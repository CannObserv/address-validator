/**
 * theme.js — Dark mode toggle with localStorage persistence.
 *
 * Default: follows prefers-color-scheme. Manual toggle overrides and
 * persists to localStorage. An inline script in <head> handles
 * synchronous init to prevent FOUC; this module registers listeners.
 */
export var KEY = 'theme';

export function apply(theme) {
    document.documentElement.classList.toggle('dark', theme === 'dark');
}

/* Restore saved preference or follow system */
var stored = localStorage.getItem(KEY);
if (stored) {
    apply(stored);
} else {
    apply(window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
}

/* Clear page snapshots htmx saved before #500 (raw addresses included): with its
   history cache off, htmx itself clears them only on the next filter or Back */
localStorage.removeItem('htmx-history-cache');

/* React to OS-level changes when no manual override exists */
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', function (e) {
    if (!localStorage.getItem(KEY)) {
        apply(e.matches ? 'dark' : 'light');
    }
});

/* Toggle button */
document.addEventListener('click', function (e) {
    if (!e.target.closest('#theme-toggle')) return;
    var next = document.documentElement.classList.contains('dark') ? 'light' : 'dark';
    localStorage.setItem(KEY, next);
    apply(next);
});
