'use strict';
const CACHE='newwave-release-shell-v2';
const SHELL=['/release','/release.js','/release.css','/release.webmanifest','/release-icon.svg','/release-icon-192.png','/release-icon-512.png'];
self.addEventListener('install',event=>event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(SHELL)).then(()=>self.skipWaiting())));
self.addEventListener('activate',event=>event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(key=>key!==CACHE).map(key=>caches.delete(key)))).then(()=>self.clients.claim())));
self.addEventListener('fetch',event=>{
 const request=event.request,url=new URL(request.url);
 if(request.method!=='GET'||url.origin!==location.origin||url.pathname.startsWith('/release/api/'))return;
 if(request.mode==='navigate'&&(url.pathname==='/release'||url.pathname==='/release/')){
  event.respondWith(fetch(request).catch(()=>caches.match('/release')));return;
 }
 if(SHELL.includes(url.pathname))event.respondWith(caches.match(request).then(cached=>cached||fetch(request).then(response=>{const copy=response.clone();caches.open(CACHE).then(cache=>cache.put(request,copy));return response})));
});
