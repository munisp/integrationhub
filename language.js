const marketCode=location.pathname.split('/')[1]==='m'?location.pathname.split('/')[2]:'LAB';
const prefix=marketCode==='LAB'?'':'/m/'+marketCode;
let lang='en',marketInfo;
const words={
'Market':['Mercado','Soko'],'Language':['Idioma','Lugha'],'SIMULATION ONLY':['APENAS SIMULAÇÃO','UIGAJI PEKEE'],
'Local session':['Sessão local','Kipindi cha ndani'],'Reset market':['Reiniciar mercado','Futa data ya soko'],
'Website':['Site','Tovuti'],'Copy base URL':['Copiar URL base','Nakili URL'],'Copied':['Copiado','Imenakiliwa'],
'Simulated outcome':['Resultado simulado','Matokeo ya uigaji'],'New request':['Novo pedido','Ombi jipya'],'Request body':['Pedido','Ombi'],'Provider response':['Resposta simulada','Jibu la mtoa huduma'],
'Run a request to inspect the response.':['Envie um pedido para ver a resposta.','Tuma ombi ili kuona jibu.'],
'Send simulation →':['Simular →','Tuma ombi →'],'Retry same key':['Repetir com a mesma chave','Rudia kwa ufunguo uleule'],
'Adapter details':['Detalhes do perfil','Maelezo ya wasifu'],'Callback queue':['Fila de eventos','Foleni ya matukio'],'Session activity':['Atividade da sessão','Historia ya kipindi'],'Export trace':['Exportar registo','Pakua kumbukumbu'],
'Clear this market?':['Limpar este mercado?','Futa soko hili?'],'Other markets are unaffected.':['Os outros mercados não serão afetados.','Masoko mengine hayataathiriwa.'],'Cancel':['Cancelar','Ghairi'],'Clear records':['Apagar registos','Futa rekodi'],
'Local inbox only':['Caixa de entrada local','Kikasha cha ndani tu'],'Check status':['Consultar estado','Angalia hali'],'Simulate 503':['Simular erro 503','Iga hitilafu 503'],'Deliver':['Entregar','Wasilisha'],'Redeliver':['Reenviar','Tuma tena'],'Retry delivery':['Repetir entrega','Jaribu tena'],
'Success':['Sucesso','Mafanikio'],'Pending':['Pendente','Inasubiri'],'Decline':['Recusa','Kataa'],'Provider outage':['Serviço indisponível','Huduma haipatikani'],'Rate limit':['Limite de pedidos','Kikomo cha maombi'],'Slow response':['Resposta lenta','Jibu la polepole'],'Reply lost after commit':['Resposta perdida após registo','Jibu limepotea baada ya kuhifadhi'],'Fail once, then recover':['Falhar uma vez','Shindwa mara moja'],'Duplicate callback':['Evento duplicado','Tukio lililorudiwa'],
'profiles':['perfis','wasifu'],'waiting':['em espera','inasubiri'],'accepted':['aceites','zimekubaliwa'],'attempts':['tentativas','majaribio'],
'Synthetic scenarios only. No live provider calls.':['Cenários fictícios. Sem ligação a prestadores reais.','Uigaji tu. Hakuna mawasiliano na watoa huduma halisi.'],
'Illustrative scenario':['Cenário fictício','Mfano wa uigaji'],'Client fixture':['Perfil de teste','Jaribio la programu'],
'Callbacks appear here when a provider emits an event.':['Os eventos simulados aparecem aqui.','Matukio yataonekana hapa.'],'Waiting for a simulated request.':['A aguardar um pedido.','Inasubiri ombi.'],
'Notification':['Notificação','Arifa'],'Identity':['Identidade','Utambulisho'],'Tax Receipt':['Recibo fiscal','Risiti ya kodi'],'Wallet':['Carteira','Pochi'],'Supplier Credit':['Crédito ao fornecedor','Mkopo wa msambazaji'],'Premium':['Prémio','Ada ya bima'],'Transfer':['Transferência','Uhamisho'],'Settlement':['Liquidação','Malipo'],
'Test data only. Simulation does not verify connectivity or authorize release.':['Apenas dados fictícios. A simulação não comprova a ligação nem autoriza a entrada em produção.','Data ya majaribio pekee. Uigaji hauthibitishi muunganisho wala kuidhinisha uzinduzi.'],
'Sending…':['A enviar…','Inatuma…'],'Check request':['Verifique o pedido','Kagua ombi'],'Disconnected':['Sem ligação','Hakuna muunganisho']
};
const french={
'Market':'Marché','Language':'Langue','SIMULATION ONLY':'SIMULATION UNIQUEMENT','Local session':'Session locale','Reset market':'Réinitialiser le marché',
'Website':'Site','Copy base URL':'Copier l’URL de base','Copied':'Copié','Simulated outcome':'Résultat simulé','New request':'Nouvelle demande','Request body':'Requête','Provider response':'Réponse simulée',
'Run a request to inspect the response.':'Envoyez une demande pour afficher la réponse.','Send simulation →':'Simuler →','Retry same key':'Réessayer avec la même clé',
'Adapter details':'Détails du profil','Callback queue':'File des notifications','Session activity':'Activité de la session','Export trace':'Exporter le journal',
'Clear this market?':'Réinitialiser ce marché ?','Other markets are unaffected.':'Les autres marchés restent inchangés.','Cancel':'Annuler','Clear records':'Effacer les données',
'Local inbox only':'Réception locale uniquement','Check status':'Vérifier le statut','Simulate 503':'Simuler une erreur 503','Deliver':'Envoyer','Redeliver':'Renvoyer','Retry delivery':'Réessayer l’envoi',
'Success':'Succès','Pending':'En attente','Decline':'Refus','Provider outage':'Service indisponible','Rate limit':'Limite de requêtes','Slow response':'Réponse lente','Reply lost after commit':'Réponse perdue après enregistrement','Fail once, then recover':'Échec au premier essai','Duplicate callback':'Notification en double',
'profiles':'profils','waiting':'en attente','accepted':'acceptées','attempts':'tentatives','Synthetic scenarios only. No live provider calls.':'Scénarios fictifs. Aucun appel aux prestataires réels.',
'Illustrative scenario':'Scénario fictif','Client fixture':'Profil de test','Callbacks appear here when a provider emits an event.':'Les notifications simulées apparaissent ici.','Waiting for a simulated request.':'En attente d’une demande.',
'Notification':'Notification','Identity':'Identité','Tax Receipt':'Reçu fiscal','Wallet':'Portefeuille','Supplier Credit':'Crédit fournisseur','Premium':'Prime','Transfer':'Virement','Settlement':'Règlement',
'Test data only. Simulation does not verify connectivity or authorize release.':'Données fictives. La simulation ne vérifie pas la connexion et ne vaut pas autorisation de mise en production.',
'Sending…':'Envoi…','Check request':'Vérifiez la demande','Disconnected':'Déconnecté'
};
const tr=x=>lang==='fr'?(french[x]||x):words[x]?.[{pt:0,sw:1}[lang]]||x;
async function setup(){
 const r=await fetch('/api/markets');if(!r.ok)throw Error('Market registry unavailable');
 const {markets}=await r.json();
 markets.LAB={name:'Integration Lab',currency:'Multi',languages:['en'],zone:'UTC'};
 marketInfo=markets[marketCode];if(!marketInfo)throw Error('Unknown market');
 const params=new URLSearchParams(location.search);
 lang=marketInfo.languages.includes(params.get('lang'))?params.get('lang'):marketInfo.languages[0];
 document.documentElement.lang=lang;
 const twin=document.getElementById('twin');
 twin.href=(prefix||'/m/ST')+'/finance';
 twin.textContent=({pt:'Gémeo financeiro',sw:'Mfumo wa fedha',fr:'Jumeau financier'})[lang]||'Financial twin'+(prefix?'':' · ST');
 const country=document.querySelector('#market'),language=document.querySelector('#language');
 for(const [code,m] of Object.entries(markets))country.add(new Option(m.name+' · '+m.currency,code));
 country.value=marketCode;
 for(const l of marketInfo.languages)language.add(new Option({en:'English',pt:'Português',sw:'Kiswahili',fr:'Français'}[l],l));
 language.value=lang;
 const go=(code,l)=>location.assign('/m/'+code+'/?app='+id.split('/')[0]+'&lang='+l);
 country.onchange=()=>go(country.value,markets[country.value].languages[0]);language.onchange=()=>go(marketCode,language.value);
 const walk=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);let node;
 while(node=walk.nextNode()){const label=node.data.trim();if(words[label])node.data=tr(label)}
 document.title='NewWave Integration Hub • '+marketInfo.name;
 document.querySelector('h1').textContent=marketInfo.name;
 document.querySelector('#zone').textContent=marketInfo.zone.replaceAll('_',' ')+'  ·  '+marketInfo.currency;
}
