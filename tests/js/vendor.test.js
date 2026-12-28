// @vitest-environment node
/**
 * The admin pages load the htmx that package.json pins (#530).
 *
 * Dependabot, npm audit and security alerts read package.json, not the served file.
 * So a bump stays red until `npm run vendor:htmx` has put it on the page.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const root = new URL('../../', import.meta.url);
const read = (path) => readFileSync(new URL(path, root));

describe('the htmx the admin pages load', () => {
    const pinned = JSON.parse(read('package.json')).dependencies['htmx.org'];
    const name = `htmx-${pinned}.min.js`;
    const fix = `package.json pins htmx ${pinned}: run npm ci && npm run vendor:htmx`;

    it('is pinned to one exact version', () => {
        expect(pinned).toMatch(/^\d+\.\d+\.\d+$/);
    });

    it('is the version npm installed', () => {
        const { version } = JSON.parse(read('node_modules/htmx.org/package.json'));
        expect(version, fix).toBe(pinned);
    });

    it('is the only file in vendor/, as published', () => {
        const vendor = 'src/address_validator/static/admin/vendor/';
        expect(readdirSync(new URL(vendor, root)), fix).toEqual([name]);
        const published = read('node_modules/htmx.org/dist/htmx.min.js');
        expect(read(vendor + name).equals(published), fix).toBe(true);
    });

    it('is the one base.html names', () => {
        const html = read('src/address_validator/templates/admin/base.html').toString();
        expect(html.match(/htmx-[\w.-]+\.min\.js/g), fix).toEqual([name]);
    });
});
