import { describe, it, expect, beforeEach, vi } from 'vitest';
import { failureMessage, initStatus } from '../../src/address_validator/static/admin/js/status.js';

const SAVE = { verb: 'post', path: '/admin/candidates/abc/status' };
const FILTER = { verb: 'get', path: '/admin/audit/' };
const BADGE = { verb: 'get', path: '/admin/_partials/candidates_badge' };

/* A new <body> each time, so listeners from the last test are gone */
function setupDOM() {
    document.documentElement.replaceChild(document.createElement('body'), document.body);
    document.body.innerHTML = `
        <button id="pressed">Reject</button>
        <p id="page-status" role="status"></p>
        <template id="page-status-failed"><span><strong>Failed:</strong> <span data-message></span></span></template>
    `;
    return document.getElementById('page-status');
}

/* What htmx does: announce the request from the pressed control, then send it */
function send(requestConfig) {
    const xhr = new EventTarget();
    xhr.status = 0;
    const event = new CustomEvent('htmx:beforeSend', {
        bubbles: true,
        detail: { requestConfig, xhr },
    });
    document.getElementById('pressed').dispatchEvent(event);
    return (outcome, status = 0) => {
        xhr.status = status;
        xhr.dispatchEvent(new Event(outcome));
    };
}

function box(top, bottom) {
    return () => ({ top, bottom, left: 0, right: 100 });
}

describe('initStatus()', () => {
    let line;
    beforeEach(() => {
        line = setupDOM();
    });

    it('returns null when there is no status line', () => {
        document.body.innerHTML = '';
        expect(initStatus()).toBeNull();
    });

    it.each([
        ['load', 500],
        ['error', 0],
        ['timeout', 0],
    ])('says so on %s', (outcome, status) => {
        initStatus();
        send(SAVE)(outcome, status);
        expect(line.textContent).toMatch(/^Failed: .*The change may not have been saved\.$/);
    });

    it('keeps the same live region and replaces the last message', () => {
        initStatus();
        send(SAVE)('timeout');
        send(SAVE)('error');
        expect(document.getElementById('page-status')).toBe(line);
        expect(line.querySelectorAll('strong')).toHaveLength(1);
        expect(line.textContent).toContain("Couldn't reach the server");
    });

    it('ignores the nav badge, which nobody asked for', () => {
        initStatus();
        send(BADGE)('load', 500);
        send(BADGE)('error');
        send(BADGE)('timeout');
        expect(line.textContent).toBe('');
    });

    it('stays quiet when the request works', () => {
        initStatus();
        send(SAVE)('load', 200);
        expect(line.textContent).toBe('');
    });

    it('still says so when a filter has removed the pressed button', () => {
        initStatus();
        const finish = send(SAVE);
        document.getElementById('pressed').remove();
        finish('load', 500);
        expect(line.textContent).toContain('Failed:');
    });
});

describe('failureMessage()', () => {
    it('says a refused change was not saved', () => {
        expect(failureMessage('load', 'post', 404)).toBe(
            "The server didn't accept that (error 404). The change wasn't saved."
        );
    });

    it.each([
        ['load', 422],
        ['load', 500],
        ['error', 0],
        ['timeout', 0],
    ])('never talks about saving after a filter: %s %i', (outcome, status) => {
        const message = failureMessage(outcome, FILTER.verb, status);
        expect(message).toContain("The list hasn't changed.");
        expect(message).not.toContain('saved');
    });

    it('explains an expired login', () => {
        expect(failureMessage('load', 'post', 401)).toContain("You're signed out");
    });
});

describe('a message that covers the pressed button', () => {
    async function announceOver(buttonBox) {
        const line = setupDOM();
        const button = document.getElementById('pressed');
        line.getBoundingClientRect = box(500, 540);
        button.getBoundingClientRect = buttonBox;
        window.scrollBy = vi.fn();
        button.focus();
        initStatus();
        line.textContent = 'Rejected 123 Main St';
        await Promise.resolve();
        return window.scrollBy;
    }

    it('scrolls the button clear', async () => {
        expect(await announceOver(box(510, 530))).toHaveBeenCalledWith(0, 38);
    });

    it('leaves the page alone when nothing is covered', async () => {
        expect(await announceOver(box(100, 130))).not.toHaveBeenCalled();
    });
});
