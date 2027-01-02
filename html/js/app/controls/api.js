// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later
// @ts-check

/**
 * The network calls of the Controls page.
 * This file knows all the URLs. No other file in the island knows them.
 * @module
 */

/**
 * @param {string} url
 * @param {object} [body]
 * @returns {Promise<any>} Rejects with an Error that the page can show.
 */
async function ask(url, body) {
    /** @type {RequestInit} */
    const options = { cache: 'no-store' }
    if (body) {
        options.method = 'POST'
        options.body = JSON.stringify(body)
    }
    let response
    try {
        response = await fetch(url, options)
    } catch (e) {
        throw new Error('pi-Stomp cannot be reached')
    }
    const reply = await response.json().catch(() => null)
    if (!response.ok || reply === null) {
        throw new Error((reply && reply.error) || 'pi-Stomp cannot be reached')
    }
    return reply
}

/**
 * @param {string} bundle Empty for the device.
 * @returns {Record<string, string>}
 */
function where(bundle) {
    return bundle ? { scope: 'pedalboard', bundlepath: bundle } : { scope: 'device' }
}

/**
 * @param {string} bundle Empty for the device.
 * @returns {Promise<import('./model.js').Reply>}
 */
export function read(bundle) {
    return ask('/controls/?' + new URLSearchParams(where(bundle)))
}

/**
 * @param {string} bundle Empty for the device.
 * @param {string} control
 * @param {string} gesture
 * @param {import('./model.js').Action|null} value Null removes the setting.
 * @param {string} revision
 * @returns {Promise<import('./model.js').Reply>}
 */
export function save(bundle, control, gesture, value, revision) {
    return ask('/controls/save', Object.assign({ control, gesture, value, revision }, where(bundle)))
}

/** @returns {Promise<Record<string, number>>} */
export function counts() {
    return ask('/controls/summary').then((reply) => reply.counts)
}

/** @returns {Promise<import('./model.js').Board[]>} The user's own pedalboards. */
export function boards() {
    return ask('/pedalboard/list').then((list) => list
        .filter((b) => !b.factory && !b.broken)
        .map((b) => ({ bundle: b.bundle, title: b.title })))
}

/**
 * @param {string} bundle
 * @returns {Promise<any>}
 */
export function pedalboardInfo(bundle) {
    return ask('/pedalboard/info/?' + new URLSearchParams({ bundlepath: bundle }))
}
