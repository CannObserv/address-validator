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

function fire(type, requestConfig, status = 0) {
    document
        .getElementById('pressed')
        .dispatchEvent(
            new CustomEvent(type, { bubbles: true, detail: { requestConfig, xhr: { status } } })
        );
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
        ['htmx:responseError', 500],
        ['htmx:sendError', 0],
        ['htmx:timeout', 0],
    ])('says so on %s', (type, status) => {
        initStatus();
        fire(type, SAVE, status);
        expect(line.textContent).toMatch(/^Failed: .*The change may not have been saved\.$/);
    });

    it('keeps the same live region and replaces the last message', () => {
        initStatus();
        fire('htmx:timeout', SAVE);
        fire('htmx:sendError', SAVE);
        expect(document.getElementById('page-status')).toBe(line);
        expect(line.querySelectorAll('strong')).toHaveLength(1);
        expect(line.textContent).toContain("Couldn't reach the server");
    });

    it('ignores the nav badge, which nobody asked for', () => {
        initStatus();
        fire('htmx:responseError', BADGE, 500);
        fire('htmx:sendError', BADGE);
        fire('htmx:timeout', BADGE);
        expect(line.textContent).toBe('');
    });
});

describe('failureMessage()', () => {
    it('says a refused change was not saved', () => {
        expect(failureMessage('htmx:responseError', 'post', 404)).toBe(
            "The server didn't accept that (error 404). The change wasn't saved."
        );
    });

    it.each([
        ['htmx:responseError', 422],
        ['htmx:responseError', 500],
        ['htmx:sendError', 0],
        ['htmx:timeout', 0],
    ])('never talks about saving after a filter: %s %i', (type, status) => {
        const message = failureMessage(type, FILTER.verb, status);
        expect(message).toContain("The list hasn't changed.");
        expect(message).not.toContain('saved');
    });

    it('explains an expired login', () => {
        expect(failureMessage('htmx:responseError', 'post', 401)).toContain("You're signed out");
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
