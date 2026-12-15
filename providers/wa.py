"""Local synthetic checkout and messaging fixtures. No network operations."""
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, urlsplit, unquote

COST = "line_items[0][price_data]"
REF = "sim-wa-01"
FLOWS = {
    "paystack": ("/transaction/initialize", "reference", "amount", "currency", 1),
    "flutterwave": ("/v3/payments", "tx_ref", "amount", "currency", 100),
    "monnify": ("/api/v1/merchant/transactions/init-transaction", "paymentReference", "amount", "currencyCode", 100),
    "stripe": ("/v1/checkout/sessions", "client_reference_id", COST+"[unit_amount]", COST+"[currency]", 1)
}
def entry(name, path, body, source):
    return dict(name=name, path=path, body=body, method="POST", source="server/services/"+source+".ts")

CATALOG = {
    p: entry(p.title(), route, {key: REF, amount: 20000//scale, cur: "NGN"}, "payments/providers/"+p)
    for p, (route,key,amount,cur,scale) in FLOWS.items()
}
CATALOG["paystack"]["body"]["email"] = "demo@example.invalid"
CATALOG.update({
    "telegram": entry("Telegram Bot", "/botSIM/sendMessage", dict(chat_id=100,text="Simulation"), "telegramSender"),
    "crc": entry("CRC", "/v1/reports", dict(bureau_event="repayment",account_ref=REF), "compliance/bureau"),
    "creditregistry": entry("CreditRegistry", "/api/reports", dict(bureau_event="repayment",account_ref=REF), "compliance/bureau"),
    "fx": {**entry("FX quotes", "/rates/EUR:STN", {}, "fxPayouts"), "method":"GET"},
    "meta": entry("Meta WhatsApp", "/v21.0/000000/messages", dict(messaging_product="whatsapp", to="000000", type="text", text={"body":"Simulation"}), "waSender"),
    "twilio": entry("Twilio SMS", "/2010-04-01/Accounts/AC000/Messages.json", dict(To="+000000", From="Test", Body="Simulation"), "smsSender"),
    "africastalking": entry("Africa's Talking", "/version1/messaging", dict(username="sandbox", to="000000", message="Simulation"), "smsSender"),
    "resend": entry("Resend", "/emails", {"from":"test@example.invalid", "to":["demo@example.invalid"], "subject":"Simulation", "text":"Test"}, "email/resend")
})
MISSING = (404, {"error":"unknown simulation route or reference"})
BAD = (400, {"error":"invalid simulation payload"})

def message(p, path, b, scenario, ref):
    ok = path == CATALOG[p]["path"]
    if p == "meta":
        ok = re.fullmatch(r"/v\d+\.\d+/\w+/messages",path)
        typ = b.get("type")
        if b.get("messaging_product") != "whatsapp" or not isinstance(typ,str) or not b.get(typ):
            return BAD
    if p == "twilio":
        ok = re.fullmatch(r"/2010-04-01/Accounts/\w+/Messages.json",path)
        if not b.get("Body"):
            return BAD
    if not ok:
        return MISSING
    if not b.get("To" if p == "twilio" else "to"):
        return BAD
    if p == "africastalking" and not b.get("message"):
        return BAD
    if p == "resend" and not (b.get("html") or b.get("text")):
        return BAD
    failed = scenario == "decline"
    if p == "africastalking":
        return 201, {"SMSMessageData":{"Recipients":[{"status":"Rejected" if failed else "Success","messageId":ref,"statusCode":403 if failed else 101}]}}
    if failed:
        if p == "meta":
            return 400, {"error":{"message":"Simulated recipient refusal","code":131026}}
        return 400, {"message":"Simulated recipient refusal"}
    if p == "meta":
        mid = "wamid."+ref
        status = dict(id=mid,status="delivered",recipient_id="000000",timestamp="1797336000")
        value = dict(messaging_product="whatsapp", statuses=[status], metadata={"phone_number_id":"000000"})
        cb = dict(object="whatsapp_business_account",entry=[dict(id="000",changes=[dict(field="messages",value=value)])])
        result = (200, dict(messaging_product="whatsapp",messages=[dict(id=mid)]))
        return result if scenario=="pending" else (*result,cb)
    if p == "twilio":
        result = (201, dict(sid="SM"+ref,status="queued"))
        return result if scenario=="pending" else (*result, dict(MessageSid="SM"+ref,MessageStatus="delivered"))
    return 200, dict(id=ref)

def handle(provider,method,path,body,headers,scenario,ref,state):
    p = provider
    if p not in CATALOG:
        return MISSING
    parsed = urlsplit(path)
    path = parsed.path
    if not isinstance(body,dict):
        return BAD
    if p=="fx":
        if method!="GET" or not re.fullmatch(r"/rates/[A-Z]{3}:[A-Z]{3}",path):
            return MISSING
        quote = {"/rates/EUR:STN":"24.50000000","/rates/STN:EUR":"0.04081633"}.get(path)
        if not quote or scenario=="decline":
            return MISSING
        return (503,{"error":"rate pending"}) if scenario=="pending" else (200,{"rate":quote})
    if p in ("crc","creditregistry"):
        if method!="POST" or path!=CATALOG[p]["path"]:
            return MISSING
        if not body.get("account_ref") or body.get("bureau_event") not in ("disbursement","repayment","delinquency","cure","closure"):
            return BAD
        if scenario=="decline":
            return 422,{"error":"report rejected"}
        return (202 if scenario=="pending" else 201),dict(report_id=ref,status="queued" if scenario=="pending" else "accepted")
    if p=="telegram":
        if method!="POST" or path!="/botSIM/sendMessage":
            return MISSING
        if not body.get("chat_id") or not body.get("text"):
            return BAD
        if scenario=="decline":
            return 403,dict(ok=False,error_code=403,description="Simulated bot blocked")
        if scenario=="pending":
            return 429,dict(ok=False,error_code=429,parameters={"retry_after":2})
        state["last_message_id"]=state.get("last_message_id",0)+1
        return 200,dict(ok=True,result=dict(message_id=state["last_message_id"],chat=dict(id=100,type="private")))
    if p not in FLOWS:
        return message(p,path,body,scenario,ref) if method=="POST" else MISSING
    if p=="monnify" and path=="/api/v1/auth/login" and method=="POST":
        return 200,dict(requestSuccessful=True,responseBody=dict(accessToken="sim-only",expiresIn=3600))
    route,k,a,c,scale = FLOWS[p]
    records = state.setdefault("transactions",{})
    if method=="POST" and path==route:
        key = body.get(k)
        cur = str(body.get(c,"")).upper()
        if not isinstance(key,str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}",key) or not re.fullmatch("[A-Z]{3}",cur):
            return BAD
        try:
            amount = Decimal(str(body.get(a)))
            if not amount.is_finite() or not 0 < amount <= 10**12 or amount.as_tuple().exponent < -2:
                return BAD
            cents = amount*scale
            if cents != int(cents):
                return BAD
        except (InvalidOperation,ValueError):
            return BAD
        row = records.setdefault(key,[int(cents),cur,ref])
        if row[:2] != [int(cents),cur]:
            return 409, {"error":"reference reused with different terms"}
    elif method=="GET":
        query = parse_qs(parsed.query)
        if p=="stripe" and path==route or p=="flutterwave" and path=="/v3/transactions/verify_by_reference":
            key = query.get(k,[""])[0]
        elif p=="paystack" and path.startswith("/transaction/verify/") or p=="monnify" and path.startswith("/api/v2/transactions/"):
            key = unquote(path.split("/",3)[-1] if p=="paystack" else path.split("/",4)[-1])
        else:
            return MISSING
        if key not in records:
            return MISSING
        row = records[key]
    else:
        return MISSING
    cents,cur,uid = row
    url = "https://checkout.invalid/"+uid
    win,wait = scenario=="success", scenario=="pending"
    if p=="paystack":
        init = dict(status=True,data=dict(reference=key,authorization_url=url,access_code=uid))
        data = dict(reference=key,status="success" if win else "pending" if wait else "failed",amount=cents,currency=cur,metadata={})
        check = dict(status=True,data=data)
        cb = dict(event="charge.success",data=data) if win else None
    elif p=="flutterwave":
        init = dict(status="success",data=dict(link=url))
        data = dict(tx_ref=key,status="successful" if win else "pending" if wait else "failed",amount=cents/100,currency=cur)
        check = dict(status="success",data=data)
        cb = dict(event="charge.completed",data=data)
    elif p=="monnify":
        init = dict(requestSuccessful=True,responseBody=dict(checkoutUrl=url,transactionReference=uid,paymentReference=key))
        data = dict(paymentReference=key,transactionReference=uid,paymentStatus="PAID" if win else "PENDING" if wait else "FAILED",amountPaid=cents/100,currency=cur)
        check = dict(requestSuccessful=True,responseBody=data)
        cb = dict(eventType="SUCCESSFUL_TRANSACTION" if win else "FAILED_TRANSACTION",eventData=data)
    else:
        init = dict(id="cs_test_"+uid,url=url)
        data = dict(id=init["id"],client_reference_id=key,currency=cur.lower(),amount_total=cents,payment_status="paid" if win else "unpaid",status="complete" if win else "open" if wait else "expired")
        check = dict(data=[data])
        cb = dict(id="evt_"+uid,type="checkout.session.completed" if win else "checkout.session.expired",data=dict(object=data))
    if method=="GET":
        return 200,check
    return (200,init,cb) if cb and not wait else (200,init)
