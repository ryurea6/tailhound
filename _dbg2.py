
import json, base64, requests, struct
M="9D45aLoVt6eVoRq7119kKp28Msg7AQh8E7T7VRZJpump"
payload={"jsonrpc":"2.0","id":1,"method":"getProgramAccounts","params":[
 "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
 {"encoding":"base64","filters":[{"dataSize":165},{"memcmp":{"offset":32,"bytes":M}}],
  "dataSlice":{"offset":64,"length":8}}]}
for ep in ["https://api.mainnet-beta.solana.com","https://solana-rpc.publicnode.com"]:
    try:
        r=requests.post(ep,json=payload,timeout=40)
        print(ep, r.status_code, len(r.text))
        if r.status_code==200:
            d=r.json()
            res=d.get("result")
            if res:
                amts=[]
                for item in res:
                    raw=item["account"]["data"][0]
                    amts.append(struct.unpack("<Q", base64.b64decode(raw))[0])
                amts.sort(reverse=True)
                print("  accounts:", len(amts), "top5 share of total:", round(100*sum(amts[:5])/max(sum(amts),1),2), "%")
                break
            else:
                print("  err:", str(d)[:200])
    except Exception as e:
        print(ep,"EXC",e)
