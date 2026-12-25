/**
 * status.js — Says in the page's status line when an HTMX request fails.
 *
 * htmx swaps nothing on an error, a lost connection or a timeout, so without
 * this nobody is told. Successes are written by the server, out of band.
 */

/* Nav fragments load themselves on every page: nobody asked for them */
var BACKGROUND = '/admin/_partials/';

/** What a failed request means for the person who made it. `outcome` is load, error or timeout. */
export function failureMessage(outcome, verb, httpStatus) {
    var saving = verb !== 'get';
    var unsure = saving ? 'The change may not have been saved.' : "The list hasn't changed.";

    if (outcome === 'timeout') return 'The server took too long to answer. ' + unsure;
    if (outcome === 'error') return "Couldn't reach the server. " + unsure;
    if (httpStatus === 401) {
        return "You're signed out. Sign in again in another tab, then retry here.";
    }
    if (httpStatus >= 500) return 'The server had a problem (error ' + httpStatus + '). ' + unsure;
    return (
        "The server didn't accept that (error " +
        httpStatus +
        '). ' +
        (saving ? "The change wasn't saved." : unsure)
    );
}

export function initStatus() {
    var line = document.getElementById('page-status');
    var failed = document.getElementById('page-status-failed');

    if (!line || !failed) return null;

    function fail(message) {
        var content = failed.content.cloneNode(true);
        content.querySelector('[data-message]').textContent = message;
        line.replaceChildren(content);
    }

    /* Listen on the request, not for htmx's error events: those start at the control
       that was pressed, and go nowhere once a filter has swapped it out of the page */
    document.body.addEventListener('htmx:beforeSend', function (e) {
        var xhr = e.detail.xhr;
        var config = e.detail.requestConfig;
        if (config.path.startsWith(BACKGROUND)) return;

        ['load', 'error', 'timeout'].forEach(function (outcome) {
            xhr.addEventListener(outcome, function () {
                if (outcome === 'load' && xhr.status < 400) return;
                fail(failureMessage(outcome, config.verb, xhr.status));
            });
        });
    });

    /* The line stays on screen while the page scrolls, so it can cover the
       control that was just pressed: scroll that control clear (WCAG 2.4.11) */
    function uncoverFocus() {
        var focused = document.activeElement;
        if (!line.textContent || !focused || focused === document.body) return;
        var a = line.getBoundingClientRect();
        var b = focused.getBoundingClientRect();
        if (b.top < a.bottom && b.bottom > a.top && b.left < a.right && b.right > a.left) {
            window.scrollBy(0, b.bottom - a.top + 8);
        }
    }
    new MutationObserver(uncoverFocus).observe(line, { childList: true, subtree: true });

    return { fail: fail };
}

initStatus();
