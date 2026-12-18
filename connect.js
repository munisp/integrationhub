'use strict';
const $ = (id) => document.getElementById(id);
const MODE_LABEL = {success: 'Approve', decline: 'Decline', pending: 'Leave pending', unavailable: 'Provider down (503)', 'rate-limit': 'Rate limited (429)', slow: 'Slow (2.5 s)'};
const KIND_LABEL = {checkout: 'Card checkout', recurring: 'Recurring charge', 'virtual-account': 'Bank transfer account', transfer: 'Payout to bank'};
const EVENT_LABEL = {'checkout.session.completed': 'Payment succeeded', 'charge.success': 'Payment succeeded', 'charge.completed': 'Payment succeeded', 'transfer.completed': 'Payout finished', 'nip.paid': 'Transfer received', 'nip.expired': 'Account expired'};
const RAIL_LABEL = {paystack: 'Card payments (Paystack format)', nibss: 'Bank transfers (NIBSS NIP format)', flutterwave: 'Card payments and payouts (Flutterwave format)', stripe: 'Card payments (Stripe format)'};
let state = null;
const time = (t) => t ? new Date(t * 1000).toLocaleTimeString() : '';
const SYM = {NGN: '₦', EUR: '€', USD: '$', GBP: '£'};
const money = (kobo, cur) => (SYM[cur] || (cur ? cur + ' ' : '')) + (Number(kobo || 0) / 100).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
function el(tag, props = {}, kids = []) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) { if (k === 'text') e.textContent = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v); }
  for (const kid of [].concat(kids)) if (kid != null) e.append(kid);
  return e;
}
const pill = (s, label) => el('span', {class: 'pill ' + s, text: label || s});
const appLabel = (id) => (state.apps.find((a) => a.id === id) || {label: id}).label;
function say(text, error) { $('message').textContent = text; $('message').className = error ? 'error' : ''; }
async function act(body) {
  try {
    const r = await fetch('connect/action', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const j = await r.json();
    if (!r.ok || j.error) throw new Error(j.error || r.statusText);
    say('Done.'); await load();
  } catch (e) { say(String(e.message || e), true); }
}
function render() {
  $('apps').replaceChildren(...state.apps.map((a) => {
    const select = el('select', {id: 'mode-' + a.id, onchange: (e) => act({action: 'mode', app: a.id, mode: e.target.value})},
      state.modes.map((m) => el('option', {value: m, text: MODE_LABEL[m] || m})));
    select.value = a.mode;
    const hold = el('input', {type: 'checkbox', id: 'hold-' + a.id, onchange: (e) => act({action: 'hold', app: a.id, hold: e.target.checked})});
    hold.checked = a.hold;
    return el('article', {}, [
      el('small', {text: a.market + ' · ' + a.rails.map((r) => RAIL_LABEL[r] || r).join(' + ')}),
      el('h2', {text: a.label}),
      el('label', {for: 'mode-' + a.id}, ['What the provider does', select]),
      el('label', {class: 'toggle', for: 'hold-' + a.id}, [hold, 'Hold webhooks (simulate the app being unreachable)']),
    ]);
  }));
  $('payments').replaceChildren(...(state.payments.length ? state.payments.map((p) => {
    const buttons = [];
    if (p.kind === 'virtual-account' && p.status === 'pending') {
      buttons.push(el('button', {text: 'Customer pays', onclick: () => act({action: 'pay', ref: p.ref})}), ' ',
        el('button', {text: 'Pay ₦1 short', onclick: () => act({action: 'pay', ref: p.ref, amount: Math.max(0, p.amount - 100)})}), ' ',
        el('button', {text: 'Expire', onclick: () => act({action: 'expire', ref: p.ref})}));
    }
    if (p.kind === 'transfer' && (p.status === 'pending' || p.status === 'processing')) {
      buttons.push(el('button', {text: 'Complete payout', onclick: () => act({action: 'complete-transfer', ref: p.ref})}), ' ',
        el('button', {text: 'Fail payout', onclick: () => act({action: 'fail-transfer', ref: p.ref})}));
    }
    return el('tr', {}, [el('td', {text: time(p.created)}), el('td', {text: appLabel(p.app)}),
      el('td', {text: (KIND_LABEL[p.kind] || p.kind) + (p.account ? ' · ' + p.account : '')}), el('td', {text: p.ref}),
      el('td', {text: money(p.amount, p.currency)}), el('td', {}, pill(p.status, p.reason ? p.status + ' · ' + p.reason : null)), el('td', {}, buttons)]);
  }) : [el('tr', {}, el('td', {colspan: 7, class: 'empty', text: 'No payments yet. Start one in a connected app.'}))]));
  $('webhooks').replaceChildren(...(state.webhooks.length ? state.webhooks.map((w) => el('tr', {}, [
    el('td', {text: time(w.created)}), el('td', {text: appLabel(w.app)}), el('td', {text: EVENT_LABEL[w.event] || w.event}), el('td', {text: w.ref}),
    el('td', {text: String(w.attempts)}), el('td', {}, pill(w.status, w.status === 'retrying' ? 'retrying at ' + time(w.due) : null)),
    el('td', {class: w.last_error ? 'err' : '', title: w.last_error || '', text: w.last_code ? 'HTTP ' + w.last_code + (w.last_error ? ' · ' + w.last_error : '') : (w.last_error || '')}),
    el('td', {}, w.status !== 'delivered' ? el('button', {text: 'Send now', onclick: () => act({action: 'send', id: w.id})}) : null)]))
    : [el('tr', {}, el('td', {colspan: 8, class: 'empty', text: 'No webhooks yet.'}))]));
  $('activity').replaceChildren(...(state.activity.length ? state.activity.map((a) => el('tr', {}, [
    el('td', {text: time(a.at)}), el('td', {text: appLabel(a.app)}), el('td', {text: a.call}), el('td', {text: String(a.status)}),
    el('td', {text: a.ms + ' ms'}), el('td', {}, pill(a.outcome))]))
    : [el('tr', {}, el('td', {colspan: 6, class: 'empty', text: 'No calls yet.'}))]));
}
async function load() {
  try {
    const r = await fetch('connect/state', {cache: 'no-store'});
    if (!r.ok) throw new Error((await r.json()).error || r.statusText);
    state = await r.json(); render();
    say('Updated ' + new Date().toLocaleTimeString());
  } catch (e) { say('Could not load: ' + (e.message || e), true); }
}
$('refresh').addEventListener('click', load);
load(); setInterval(() => { if (!document.hidden && !document.activeElement?.matches('select')) load(); }, 4000);
