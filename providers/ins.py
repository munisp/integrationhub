"""Synthetic insurance contracts only. Never send webhooks, payments or records."""
from hashlib import sha256
import json
import re
from urllib.parse import unquote

AUTH = {"Authorization": "Bearer sim_only"}
CATALOG = {
    "paystack": dict(name="Paystack premium collection", method="POST",
        path="/transaction/initialize", source="server/lib/premiumPaymentGateway.ts",
        headers=AUTH, body={"email":"member@example.invalid","amount":120050,"reference":"sim-premium-1"}),
    "stripe": dict(name="Stripe insurance checkout", method="POST",
        path="/v1/checkout/sessions", source="server/stripe/stripeRouter.ts", headers=AUTH,
        body={"mode":"subscription","customer":"cus_sim1",
              "line_items[0][price_data][currency]":"usd",
              "line_items[0][price_data][unit_amount]":"1900","line_items[0][quantity]":"1",
              "line_items[0][price_data][recurring][interval]":"month",
              "success_url":"https://example.invalid/success","cancel_url":"https://example.invalid/cancel"}),
    "opensearch": dict(name="OpenSearch billing analytics", method="POST", path="/_bulk",
        source="services/python/billing-analytics-pipeline/main.py",
        body={"ndjson":'{"index":{"_index":"billing-events"}}\n{"id":"sim-1","amount":120050}\n'}),
}


def _paystack(method, path, body, scenario, ref, state):
    if method == "GET" and path.startswith("/transaction/verify/"):
        key = unquote(path[len("/transaction/verify/"):])
        if key not in state:
            return 404, {"status": False, "message": "Transaction reference not found"}
        return 200, {"status": True, "message": "Verification successful", "data": state[key]}
    if method != "POST" or path not in ("/transaction/initialize", "/transaction/charge_authorization"):
        return 404, {"status": False, "message": "Unknown transaction route"}
    initialize = path.endswith("/initialize")
    key, amount = body.get("reference"), body.get("amount")
    if (not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_.=-]{1,128}",key)
            or type(amount) is not int or not 0 < amount < 2**53
            or not re.fullmatch(r"[^@\s]+@[^@\s]+\.invalid", str(body.get("email","")))
            or (not initialize and not str(body.get("authorization_code","")).startswith("AUTH_sim"))):
        return 400, {"status": False, "message": "Require synthetic reference, positive kobo, .invalid email and synthetic authorization for debit"}
    if key in state:
        return 400, {"status": False, "message": "Duplicate Transaction Reference"}
    status = {"success":"success","decline":"failed","pending":"pending"}[scenario]
    row = {"status":status,"amount":amount,"reference":key,"channel":"card",
           "currency":"NGN","id":int(sha256(key.encode()).hexdigest()[:12],16),
           "paid_at":"2026-12-15T12:00:00Z" if status=="success" else None}
    state[key] = row
    data = {"authorization_url":"https://checkout.example.invalid/"+ref,
            "access_code":ref,"reference":key} if initialize else row
    result = (200, {"status":True,"message":"Authorization URL created" if initialize else status,"data":data})
    return result + ({"event":"charge.success","data":row},) if status=="success" else result


def _stripe(method, path, body, scenario, ref, state):
    if method == "GET" and path.startswith("/v1/checkout/sessions/"):
        key = path[len("/v1/checkout/sessions/"):]
        if key in state:
            return 200, state[key]
    if method=="POST" and path=="/v1/customers":
        return 200, {"id":"cus_"+ref,"object":"customer","livemode":False}
    if method!="POST" or path!="/v1/checkout/sessions":
        return 404, {"error":{"type":"invalid_request_error","code":"resource_missing"}}
    prefix = "line_items[0][price_data]"
    amount = str(body.get(prefix+"[unit_amount]",""))
    count = str(body.get("line_items[0][quantity]",""))
    currency = str(body.get(prefix+"[currency]",""))
    if (not re.fullmatch("[1-9][0-9]{0,7}",amount) or not re.fullmatch("[1-9][0-9]{0,4}",count)
            or not re.fullmatch("[a-z]{3}",currency) or body.get("mode") not in ("subscription","payment")
            or not all(body.get(k) for k in ("success_url","cancel_url","customer"))
            or any(k.startswith("line_items[") and not k.startswith("line_items[0]") for k in body)):
        return 400, {"error":{"type":"invalid_request_error","message":"Expected one priced checkout item"}}
    if scenario=="decline":
        return 402, {"error":{"type":"card_error","code":"card_declined","decline_code":"generic_decline"}}
    key = "cs_test_"+ref
    row = {"object":"checkout.session","livemode":False,"id":key,"mode":body["mode"],
           "url":"https://checkout.example.invalid/"+key,"amount_total":int(amount)*int(count),
           "currency":currency,"payment_status":"unpaid","status":"open"}
    state[key] = row
    if scenario=="pending":
        return 200, row
    paid = dict(row, payment_status="paid",status="complete",url=None)
    state[key] = paid
    return 200, row, {"id":"evt_"+ref,"type":"checkout.session.completed","livemode":False,"data":{"object":paid}}


def _bulk(method, path, body, scenario, ref, state):
    if method=="GET" and path=="/":
        return 200, {"name":"simulation","version":{"distribution":"opensearch","number":"2.15.0"}}
    if method!="POST" or path!="/_bulk":
        return 404, {"error":"unknown route"}
    raw = body.get("ndjson")
    try:
        if not isinstance(raw,str) or not raw.endswith("\n"):
            raise ValueError
        lines = [json.loads(line) for line in raw.splitlines()]
        if len(lines)%2 or not lines:
            raise ValueError
        indices = []
        for i in range(0,len(lines),2):
            name = lines[i]["index"]["_index"]
            if not isinstance(lines[i+1],dict) or not re.fullmatch("[a-z0-9][a-z0-9._-]{0,254}",name):
                raise ValueError
            indices.append(name)
    except (ValueError,KeyError,TypeError,RecursionError):
        return 400, {"error":{"type":"parse_exception","reason":"Expected index/document pairs and final newline"}}
    if scenario=="pending":
        return 429, {"error":{"type":"rejected_execution_exception"}}
    items = []
    for i,name in enumerate(indices):
        data = {"_index":name,"_id":ref+"-"+str(i)}
        if scenario=="decline":
            data.update(status=400,error={"type":"mapper_parsing_exception"})
        else:
            data.update(status=201,result="created")
            state[name] = state.get(name,0)+1
        items.append({"index":data})
    return 200, {"errors":scenario=="decline","took":3,"items":items}


def handle(provider, method, path, body, headers, scenario, ref, state):
    if provider in ("paystack","stripe") and headers.get("authorization") != AUTH["Authorization"]:
        return 401, {"status":False,"message":"Expected simulation bearer token"}
    if not isinstance(body,dict) or scenario not in ("success","pending","decline"):
        return 400, {"error":"invalid request"}
    handler = {"paystack":_paystack,"stripe":_stripe,"opensearch":_bulk}.get(provider)
    if not handler:
        return 404, {"error":"unknown provider"}
    return handler(method,path.split("?",1)[0],body,scenario,ref,state)
