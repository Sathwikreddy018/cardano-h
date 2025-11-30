"""
Run this script to test if the Blockfrost API is working correctly.
Save as: backend/test_balance.py
Run: python test_balance.py
"""

from pycardano import BlockFrostChainContext, Address
import requests

# Your credentials
BLOCKFROST_PROJECT_ID = "previewj81sf4i65DUnowEZhWpgD9tKWAkSOjrV"
AGENT_VAULT_ADDRESS = "addr_test1vqmdk99u06k75gtfvsmcl4mxfwpldxpem5jxcudeux2exkslrnh92"

print("=" * 60)
print("Testing Blockfrost Connection")
print("=" * 60)

# Test 1: Direct API call to Blockfrost
print("\n[TEST 1] Direct Blockfrost API call...")
try:
    url = f"https://cardano-preview.blockfrost.io/api/v0/addresses/{AGENT_VAULT_ADDRESS}"
    headers = {"project_id": BLOCKFROST_PROJECT_ID}
    response = requests.get(url, headers=headers, timeout=10)
    
    print(f"Status Code: {response.status_code}")
    
    if response.status_code == 200:
        data = response.json()
        print(f"✅ API Response:")
        print(f"   Address: {data.get('address', 'N/A')}")
        
        # Check amounts
        amounts = data.get('amount', [])
        for item in amounts:
            if item.get('unit') == 'lovelace':
                lovelace = int(item.get('quantity', 0))
                ada = lovelace / 1_000_000
                print(f"   Balance: {lovelace} lovelace ({ada} ADA)")
                break
    else:
        print(f"❌ API Error: {response.text}")
        
except Exception as e:
    print(f"❌ Exception: {e}")

# Test 2: Using PyCardano
print("\n[TEST 2] Using PyCardano BlockFrostChainContext...")
try:
    context = BlockFrostChainContext(
        project_id=BLOCKFROST_PROJECT_ID,
        base_url="https://cardano-preview.blockfrost.io/api/v0",
    )
    
    addr = Address.from_primitive(AGENT_VAULT_ADDRESS)
    print(f"✅ Address parsed successfully: {addr}")
    
    utxos = context.utxos(addr)
    print(f"✅ Found {len(utxos)} UTXOs")
    
    total = 0
    for i, utxo in enumerate(utxos):
        amount = utxo.output.amount
        try:
            coin = int(amount.coin)
        except AttributeError:
            coin = int(amount)
        
        print(f"   UTXO {i+1}: {coin} lovelace")
        total += coin
    
    print(f"\n✅ Total Balance: {total} lovelace ({total / 1_000_000} ADA)")
    
except Exception as e:
    print(f"❌ Exception: {e}")
    import traceback
    traceback.print_exc()

print("\n" + "=" * 60)
print("Diagnosis Complete")
print("=" * 60)