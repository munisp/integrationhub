'use strict';
const $ = (id) => document.getElementById(id);
const RAIL = {paystack: 'Paystack format', nibss: 'NIBSS NIP format', flutterwave: 'Flutterwave format', stripe: 'Stripe format', sepa: 'SEPA / SIBS format', mbway: 'MB WAY format'};
function el(tag, props = {}, kids = []) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) { if (k === 'text') e.textContent = v; else e.setAttribute(k, v); }
  for (const kid of [].concat(kids)) if (kid != null) e.append(kid);
  return e;
}
const list = (items, cls) => items && items.length ? el('ul', cls ? {class: cls} : {}, items.map((t) => el('li', {text: t}))) : null;
function system(s) {
  return el('div', {class: 'sys'}, [
    el('div', {class: 'kind', text: s.kind}), el('h3', {text: s.name}),
    s.operator ? el('div', {class: 'meta', text: 'Operated by ' + s.operator}) : null,
    list(s.facts), el('div', {class: 'hub', text: 'In the Hub: ' + s.hub}),
    s.test_patterns ? el('div', {class: 'tests'}, [el('strong', {text: 'Test patterns (Hub only): '}), list(s.test_patterns)]) : null,
  ]);
}
async function load() {
  const r = await fetch('systems/state', {cache: 'no-store'}); const d = await r.json();
  $('note').textContent = d.note;
  $('jump').replaceChildren(...d.markets.map((m) => el('a', {href: '#' + m.code, text: m.code + ' · ' + m.name})));
  $('countries').replaceChildren(...d.markets.map((m) => el('article', {class: 'country', id: m.code}, [
    el('small', {text: m.code + ' · ' + m.currency + ' · ' + m.zone + ' · +' + m.prefix}), el('h2', {text: m.name}),
    m.apps.length ? el('div', {class: 'chips'}, m.apps.map((a) => el('span', {class: 'chip app', text: a.label + ': ' + a.rails.map((x) => RAIL[x] || x).join(', ')}))) : el('div', {class: 'meta', text: 'No connected app uses this market yet.'}),
    ...m.systems.map(system), ...m.global_systems.map(system),
    el('div', {class: 'sys'}, [el('div', {class: 'kind', text: 'Provider console scenarios'}),
      el('div', {class: 'chips'}, m.scenarios.map((n) => el('span', {class: 'chip', text: n}))),
      el('div', {class: 'meta', text: 'Synthetic NewWave request profiles for rehearsals; they do not imply the provider\'s real API.'})]),
  ])));
  if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
}
load();
