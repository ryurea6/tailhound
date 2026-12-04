
import json, sys
sys.path.insert(0, ".")
from tailhound.chain import SolanaClient
c = SolanaClient()
m = "9D45aLoVt6eVoRq7119kKp28Msg7AQh8E7T7VRZJpump"
try:
    sup = c.token_supply(m); print("supply:", sup)
except Exception as e:
    print("supply ERR:", e)
try:
    la = c.largest_accounts(m); print("largest n:", len(la), la[:2])
except Exception as e:
    print("largest ERR:", e)
try:
    print("conc:", c.holder_concentration(m))
except Exception as e:
    print("conc ERR:", e)
