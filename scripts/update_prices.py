"""Read the cheapest listings and top offers from OpenSea, plus exchange rates
from CoinGecko, and write them to prices.json. Uses only the standard library.

prices.json is replaced only when every source was read, so a failed run keeps
the last good prices.
"""
import datetime
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

OPENSEA = os.environ.get("OPENSEA_URL", "https://api.opensea.io/api/v2")
COINGECKO = os.environ.get("COINGECKO_URL", "https://api.coingecko.com/api/v3")
RETRY_WAIT = float(os.environ.get("RETRY_WAIT", "10"))
OUT = pathlib.Path(os.environ.get("PRICES_FILE", pathlib.Path(__file__).parent.parent / "prices.json"))
SHOWN = 10
COLLECTIONS = ["Cryptokhat", "Crystalkhat", "Neokhat"]
# OpenSea currency symbol -> CoinGecko id
COINS = {
    "WETH": "weth", "ETH": "weth", "USDT": "tether", "USDC": "usd-coin", "USDC.e": "usd-coin",
    "DAI": "dai", "POL": "polygon-ecosystem-token", "MATIC": "polygon-ecosystem-token",
    "WPOL": "polygon-ecosystem-token", "WMATIC": "polygon-ecosystem-token",
}


def get(url, key=None):
    headers = {"Accept": "application/json", "User-Agent": "khat-offer-board"}
    if key:
        headers["x-api-key"] = key
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                sys.exit(f"{url} refused the request ({e.code}). The OpenSea API key may be wrong or expired.")
            if e.code < 500 and e.code != 429 or attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(RETRY_WAIT * (attempt + 1))


def in_weth(amount, symbol, usd):
    """Convert to WETH, or return None for a currency we have no rate for."""
    if symbol in ("WETH", "ETH"):
        return amount
    price = usd.get(COINS.get(symbol))
    return amount * price / usd["weth"] if price else None


def listings(slug, key, usd):
    """Cheapest listing per NFT, as {token id: (price in WETH, contract)}."""
    best, cursor = {}, None
    for _ in range(20):
        query = {"limit": 200, **({"next": cursor} if cursor else {})}
        page = get(f"{OPENSEA}/listings/collection/{slug}/best?{urllib.parse.urlencode(query)}", key)
        for order in page["listings"]:
            if order.get("status", "ACTIVE") != "ACTIVE":
                continue
            offered = ((order.get("protocol_data") or {}).get("parameters") or {}).get("offer") or [{}]
            asset = order.get("asset") or {}
            token = asset.get("identifier") or offered[0].get("identifierOrCriteria")
            contract = asset.get("contract") or offered[0].get("token")
            price = order.get("price_per_item") or order["price"]["current"]
            weth = in_weth(int(price["value"]) / 10 ** price["decimals"], price["currency"], usd)
            if weth is None:
                print(f"{slug} #{token}: skipped, no rate for {price['currency']}")
            elif token and contract and (token not in best or weth < best[token][0]):
                best[token] = (weth, contract)
        cursor = page.get("next")
        if not cursor:
            return best
    return best


def top_offer(slug, key, usd):
    page = get(f"{OPENSEA}/collections/{slug}/offer_aggregates?sort_direction=desc&limit=20", key)
    prices = [in_weth(o["offer_price"]["token_unit"], o["offer_price"].get("symbol"), usd) for o in page["offer_aggregates"]]
    return max((p for p in prices if p is not None), default=None)


def old_names():
    try:
        saved = json.loads(OUT.read_text())
        return {i["url"]: i["name"] for c in saved["collections"] for i in c["items"]}
    except (OSError, ValueError, KeyError):
        return {}


def main():
    key = os.environ.get("OPENSEA_API_KEY", "").strip()
    if not key:
        print("::warning::No OPENSEA_API_KEY secret is set yet, so the prices were not updated.")
        return
    ids = ",".join(sorted(set(COINS.values())))
    coins = get(f"{COINGECKO}/simple/price?ids={ids}&vs_currencies=usd,myr")
    usd = {c: v["usd"] for c, v in coins.items() if v.get("usd")}
    names = old_names()
    collections = []
    for name in COLLECTIONS:
        slug = name.lower()
        found = listings(slug, key, usd)
        if not found:
            sys.exit(f"OpenSea returned no listings for {slug}. Keeping the last prices.")
        ranked = sorted(found.items(), key=lambda kv: kv[1][0])
        items = []
        for token, (weth, contract) in ranked[:SHOWN]:
            url = f"https://opensea.io/item/polygon/{contract.lower()}/{token}"
            if url not in names:
                nft = get(f"{OPENSEA}/chain/polygon/contract/{contract}/nfts/{token}", key)["nft"]
                names[url] = (nft.get("name") or name).removesuffix(f"#{token}").strip()
            items.append({"name": names[url], "id": token, "weth": round(weth, 6), "url": url})
        last = items[-1]["weth"]
        tied = sum(round(w, 6) == last for _, (w, _) in ranked[SHOWN:])
        offer = top_offer(slug, key, usd)
        collections.append({
            "name": name, "url": f"https://opensea.io/collection/{slug}",
            "topOffer": None if offer is None else round(offer, 6),
            "listed": len(found), "tied": tied, "items": items,
        })
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rates = {"usdt": round(usd["weth"] / usd["tether"], 2), "myr": coins["weth"]["myr"]}
    OUT.write_text(json.dumps({"updatedAt": now, "rates": rates, "collections": collections}, ensure_ascii=False, indent=1) + "\n")
    print(f"Updated {OUT.name} at {now}")


if __name__ == "__main__":
    main()
