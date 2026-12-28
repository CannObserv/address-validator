/**
 * Serve the htmx that package.json pins (#530): npm run vendor:htmx
 *
 * Copies npm's file under its versioned name, points base.html at it, and removes
 * the old one. tests/js/vendor.test.js fails until this has run.
 */
import { copyFileSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';

const root = new URL('../', import.meta.url);
const admin = new URL('src/address_validator/', root);
const vendor = new URL('static/admin/vendor/', admin);
const page = new URL('templates/admin/base.html', admin);
const installed = new URL('node_modules/htmx.org/', root);

function stop(why) {
    console.error(`${why} Nothing was changed.`);
    process.exit(1);
}

function version(dir) {
    try {
        return JSON.parse(readFileSync(new URL('package.json', dir))).version;
    } catch {
        return 'no version';
    }
}

const pinned = JSON.parse(readFileSync(new URL('package.json', root))).dependencies['htmx.org'];
if (version(installed) !== pinned) {
    stop(`package.json pins htmx ${pinned}, but ${version(installed)} is installed: run npm ci.`);
}

const name = `htmx-${pinned}.min.js`;
const html = readFileSync(page, 'utf8');
const tag = /htmx-[\w.-]+\.min\.js/g;
if (html.match(tag)?.length !== 1) {
    stop('base.html should name one htmx file.');
}

copyFileSync(new URL('dist/htmx.min.js', installed), new URL(name, vendor));
writeFileSync(page, html.replace(tag, name));
for (const old of readdirSync(vendor)) {
    if (old.startsWith('htmx-') && old !== name) rmSync(new URL(old, vendor));
}
console.log(`The admin pages now load ${name}.`);
