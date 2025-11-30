import os
import json
from pycardano import (
    BlockFrostChainContext, PlutusV3Script, VerificationKeyHash, 
    TransactionBuilder, TransactionOutput, Value, Asset,AssetName,
    MultiAsset, ScriptAll, PublicKeyPolicy, TransactionId, TransactionInput
)
from blockfrost.utils import hash_script_data
from typing import List
from pycardano.address import Address # Make sure Address is imported

# --- Configuration & Initialization ---

class PolicyManager:
    """Manages the Aiken receipt policy, script, and transaction building."""

    def __init__(self, blockfrost_project_id: str, network: str):
        # 1. Initialize Blockfrost Context
        self.context = BlockFrostChainContext(
            project_id=blockfrost_project_id,
            base_url=f"https://cardano-{network}.blockfrost.io/api/v0",
            network=network
        )
        
        # 2. Load the Aiken Compiled Script (Blueprint)
        blueprint_path = os.path.join(os.path.dirname(__file__), 'artifacts', 'plutus.json')
        
        try:
            with open(blueprint_path, 'r') as f:
                blueprint = json.load(f)
            
            # The name of our validator in aiken.toml was 'receipt_policy'
            # Note: Assuming 'receipt_policy' is the first validator in the blueprint list
            validator = blueprint['validators'][0] 
            
            # Use the PlutusV3Script (required for Aiken contracts)
            self.script = PlutusV3Script(bytes.fromhex(validator['compiled_code']))
            
            # Calculate the Policy ID (Script Hash)
            # We use blockfrost.utils.hash_script_data for compatibility
            self.policy_id = hash_script_data(self.script.to_cbor_hex())
            print(f"PolicyManager initialized. Policy ID: {self.policy_id}")
            
        except FileNotFoundError:
            print(f"CRITICAL ERROR: Blueprint file not found at {blueprint_path}. Did you run 'aiken build' and 'Copy-Item'?")
            self.script = None
            self.policy_id = None
        except Exception as e:
            print(f"CRITICAL ERROR loading Plutus script: {e}")
            self.script = None
            self.policy_id = None

    def build_mint_transaction(self, utxos_to_spend: List[UTxO], owner_vkey_hash: str, asset_name: str, receiver_address: str, amount_lovelace: int = 2_000_000) -> str:
        """
        Builds an unsigned transaction that mints the receipt NFT and sends it to the receiver.
        
        :param utxos_to_spend: List of UTxOs from the dApp's payment wallet to fund the fees.
        :param owner_vkey_hash: Hash of the public key that must sign the transaction (dApp owner key).
        :param asset_name: The unique asset name for the NFT (derived from the payment tx hash).
        :param receiver_address: The address where the NFT should be sent (the payer).
        :param amount_lovelace: The ADA amount to send with the NFT (min 2 ADA required for min-utxo).
        :return: Unsigned transaction CBOR hex string.
        """
        if not self.script or not self.policy_id:
            raise RuntimeError("Aiken script failed to load or Policy ID is missing.")

        # 1. Define the minting assets
        asset_name_bytes = AssetName(bytes.fromhex(asset_name))
        
        assets_to_mint = MultiAsset({
            self.policy_id: Asset({asset_name_bytes: 1}) # Minting exactly 1 of the unique asset
        })
        
        # 2. Define the spending conditions (Minting Policy Witness)
        owner_vkh = VerificationKeyHash(bytes.fromhex(owner_vkey_hash))
        
        # The ScriptAll policy is used to satisfy the transaction witness requirement
        # when a key-signed policy is used as a minting policy in PlutusV3.
        minting_policy_witness = ScriptAll([
            PublicKeyPolicy(owner_vkh)
        ])
        
        # 3. Build the Transaction
        builder = TransactionBuilder(self.context)
        
        # Add the minting assets
        builder.mint = assets_to_mint
        
        # Add the minting policy script itself
        builder.script_policies = [self.script]
        
        # Add the UTxOs from the dApp wallet to pay for the transaction fees
        for utxo in utxos_to_spend:
            builder.add_input(utxo)

        # Output: Send the minted NFT + min-ADA to the receiver
        # The receiver address must be parsed from the string
        receiver_addr = Address.from_primitive(receiver_address)
        
        builder.add_output(
            TransactionOutput(
                receiver_addr,
                # Value must include the min-ADA (lovelace) and the minted NFT
                Value(amount_lovelace, assets_to_mint) 
            )
        )
        
        # Add a required signer (the dApp owner) to satisfy the Aiken script logic
        builder.required_signers = [owner_vkh]
        
        # Build the unsigned transaction
        unsigned_tx = builder.build() 

        # Return the unsigned transaction CBOR hex string for the frontend to sign
        return unsigned_tx.to_cbor_hex()