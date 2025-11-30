from pycardano import PaymentSigningKey, PaymentVerificationKey, Address, Network

# 1) Generate a new payment signing key
skey = PaymentSigningKey.generate()
vkey = PaymentVerificationKey.from_signing_key(skey)

# 2) Build a testnet (preview) address from this key
address = Address(vkey.hash(), network=Network.TESTNET)

# 3) Print values you need for .env
print("AGENT_VAULT_ADDRESS=", str(address))
print("AGENT_VAULT_SKEY_HEX=", skey.to_cbor().hex())
