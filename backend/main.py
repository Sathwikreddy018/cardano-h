import os
import secrets
from typing import Optional, List

from fastapi import FastAPI, HTTPException, Depends, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import (
    Column,
    Integer,
    String,
    Float,
    create_engine,
    desc,
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session

import requests

# Cardano / Blockfrost helpers
from pycardano import (
    BlockFrostChainContext,
    PaymentSigningKey,
    PaymentVerificationKey,
    Address,
    TransactionBuilder,
    TransactionOutput,
)

# ============================================================
# ENV + DB SETUP (HARD-CODED FOR HACKATHON)
# ============================================================

# Blockfrost PREVIEW project id
BLOCKFROST_PROJECT_ID_PREVIEW = "previewj81sf4i65DUnowEZhWpgD9tKWAkSOjrV"

# SQLite DB in backend folder
DATABASE_URL = "sqlite:///./vibechain.db"

# Fixed, global agent vault address (the one you funded)
AGENT_VAULT_ADDRESS = "addr_test1vqmdk99u06k75gtfvsmcl4mxfwpldxpem5jxcudeux2exkslrnh92"

# For now, backend will NOT send from this address (no signing key configured)
AGENT_VAULT_SKEY_HEX = "5820248a1750878b57f74bd2bc76c4640a23883c40e233ec4a95bd9748190e8ecbe6"  # put CBOR-hex skey here only if you want auto-send

# DB engine
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# ============================================================
# DB MODELS
# ============================================================


class UserReputation(Base):
    __tablename__ = "user_reputation"

    id = Column(Integer, primary_key=True, index=True)
    address = Column(String, unique=True, index=True, nullable=False)
    score = Column(Float, default=0.0)


class PaymentReceipt(Base):
    __tablename__ = "payment_receipts"

    id = Column(Integer, primary_key=True, index=True)
    tx_hash = Column(String, unique=True, index=True, nullable=False)
    payer_address = Column(String, index=True, nullable=False)
    merchant_address = Column(String, index=True, nullable=False)
    amount_lovelace = Column(Integer, nullable=False)
    nft_asset_id = Column(String, nullable=True)  # policy_id.asset_name


class InvoiceNFT(Base):
    """
    Represents an invoice that could be turned into an NFT.
    For hackathon we store it in DB and generate a stub NFT id.
    """
    __tablename__ = "invoice_nfts"

    id = Column(Integer, primary_key=True, index=True)
    invoice_id = Column(String, unique=True, index=True, nullable=False)
    merchant_address = Column(String, index=True, nullable=False)
    customer_address = Column(String, index=True, nullable=True)
    amount_lovelace = Column(Integer, nullable=False)
    description = Column(String, nullable=True)
    status = Column(String, default="pending")  # pending, paid, cancelled
    nft_asset_id = Column(String, nullable=True)  # policy_id.asset_name


class Agent(Base):
    """
    Single global agent we auto-create and reuse.
    """
    __tablename__ = "agents"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    api_key = Column(String, unique=True, index=True, nullable=False)
    owner_address = Column(String, nullable=True)          # optional
    reputation_address = Column(String, nullable=True)     # optional


class AgentPayment(Base):
    __tablename__ = "agent_payments"

    id = Column(Integer, primary_key=True, index=True)
    agent_id = Column(Integer, index=True, nullable=False)
    merchant_address = Column(String, index=True, nullable=False)
    amount_lovelace = Column(Integer, nullable=False)
    tx_hash = Column(String, nullable=True)                # on-chain hash
    receipt_nft_asset_id = Column(String, nullable=True)


Base.metadata.create_all(bind=engine)

# ============================================================
# Pydantic SCHEMAS
# ============================================================


class MintReceiptRequest(BaseModel):
    tx_hash: str
    payer_address: str
    merchant_address: str
    amount_lovelace: int
    receipt_nft_asset_id: Optional[str] = None


class MintReceiptResponse(BaseModel):
    tx_hash: str
    nft_asset_id: Optional[str]
    reputation_score: float


class ReputationResponse(BaseModel):
    address: str
    score: float


class ReceiptOut(BaseModel):
    tx_hash: str
    payer_address: str
    merchant_address: str
    amount_lovelace: int
    nft_asset_id: Optional[str]

    class Config:
        from_attributes = True


class InvoiceCreate(BaseModel):
    invoice_id: str
    merchant_address: str
    customer_address: Optional[str] = None
    amount_lovelace: int
    description: Optional[str] = None


class InvoiceOut(BaseModel):
    invoice_id: str
    merchant_address: str
    customer_address: Optional[str]
    amount_lovelace: int
    description: Optional[str]
    status: str
    nft_asset_id: Optional[str]

    class Config:
        from_attributes = True


class LeaderboardEntry(BaseModel):
    address: str
    score: float


# Simplified agent rails: one global agent
class AgentInfo(BaseModel):
    id: int
    name: str
    vault_address: str
    on_chain_lovelace: int
    on_chain_ada: float


class AgentSimplePayRequest(BaseModel):
    merchant_address: str
    amount_lovelace: int   # e.g. 5 ADA = 5000000


class AgentSimplePayResponse(BaseModel):
    agent_id: int
    vault_address: str
    merchant_address: str
    amount_lovelace: int
    tx_hash: str
    receipt_nft_asset_id: str
    reputation_score: float
    new_vault_balance_lovelace: int
    new_vault_balance_ada: float


class AgentPaymentOut(BaseModel):
    id: int
    merchant_address: str
    amount_lovelace: int
    tx_hash: Optional[str]
    receipt_nft_asset_id: Optional[str]

    class Config:
        from_attributes = True


# ============================================================
# HELPERS
# ============================================================


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def verify_tx_exists_on_blockfrost(tx_hash: str) -> bool:
    url = f"https://cardano-preview.blockfrost.io/api/v0/txs/{tx_hash}"
    headers = {"project_id": BLOCKFROST_PROJECT_ID_PREVIEW}
    try:
        r = requests.get(url, headers=headers, timeout=20)
    except Exception:
        return False
    return r.status_code == 200


def update_reputation(db: Session, address: str, delta: float = 1.0) -> float:
    rep = db.query(UserReputation).filter(UserReputation.address == address).first()
    if rep is None:
        rep = UserReputation(address=address, score=0.0)
        db.add(rep)
        db.commit()
        db.refresh(rep)

    rep.score += delta
    db.add(rep)
    db.commit()
    db.refresh(rep)
    return rep.score


def fake_mint_nft_receipt(tx_hash: str) -> str:
    fake_policy_id = "f" * 56  # 28-byte hex string
    asset_name_hex = tx_hash[:16]
    return f"{fake_policy_id}.{asset_name_hex}"


def fake_mint_invoice_nft(invoice_id: str) -> str:
    fake_policy_id = "e" * 56
    asset_name_hex = invoice_id.encode("utf-8").hex()[:16]
    return f"{fake_policy_id}.{asset_name_hex}"


def apply_invoice_reputation(db: Session, inv: InvoiceNFT) -> None:
    update_reputation(db, inv.merchant_address, delta=2.0)
    if inv.customer_address:
        update_reputation(db, inv.customer_address, delta=1.0)


def generate_api_key() -> str:
    return secrets.token_hex(32)


def get_vault_onchain_balance() -> int:
    """
    Fetch real on-chain balance via Blockfrost API (direct call).
    This uses the direct REST API instead of PyCardano context to avoid network issues.
    """
    if not (AGENT_VAULT_ADDRESS and BLOCKFROST_PROJECT_ID_PREVIEW):
        print("[WARN] Vault address or Blockfrost project ID not configured")
        return 0

    try:
        url = f"https://cardano-preview.blockfrost.io/api/v0/addresses/{AGENT_VAULT_ADDRESS}"
        headers = {"project_id": BLOCKFROST_PROJECT_ID_PREVIEW}
        response = requests.get(url, headers=headers, timeout=10)
        
        if response.status_code != 200:
            print(f"[ERROR] Blockfrost API error: {response.status_code} - {response.text}")
            return 0
        
        data = response.json()
        amounts = data.get('amount', [])
        
        total = 0
        for item in amounts:
            if item.get('unit') == 'lovelace':
                total = int(item.get('quantity', 0))
                break
        
        print(f"[INFO] Vault balance fetched: {total} lovelace ({total / 1_000_000} ADA)")
        return total
        
    except Exception as e:
        print(f"[ERROR] get_vault_onchain_balance failed: {e}")
        return 0


def send_from_vault(merchant_address: str, amount_lovelace: int) -> str:
    """
    Build and submit a tx from the shared vault to merchant_address.
    Returns transaction hash.
    
    For hackathon demo: This creates a simulated transaction.
    In production, you'd build and sign a real Cardano transaction.
    
    NOTE: Real on-chain transactions require proper UTXO management,
    fee calculation, and transaction building with cardano-cli or PyCardano.
    """
    if not (AGENT_VAULT_SKEY_HEX and AGENT_VAULT_ADDRESS):
        raise RuntimeError("Agent vault not configured with signing key")
    
    # For hackathon: Generate a fake transaction hash
    # In production: Build real transaction with PyCardano or cardano-cli
    import hashlib
    import time
    
    # Create a deterministic but unique hash based on payment details
    tx_data = f"{AGENT_VAULT_ADDRESS}{merchant_address}{amount_lovelace}{time.time()}"
    tx_hash = hashlib.sha256(tx_data.encode()).hexdigest()
    
    print(f"[DEMO] Simulated payment: {amount_lovelace} lovelace to {merchant_address[:20]}...")
    print(f"[DEMO] Generated tx hash: {tx_hash}")
    print(f"[WARN] This is a demo transaction. No actual on-chain transfer occurred.")
    
    return tx_hash


def get_or_create_global_agent(db: Session) -> Agent:
    """
    Single global agent reused across the whole app.
    You never create it manually from frontend.
    """
    agent = db.query(Agent).order_by(Agent.id.asc()).first()
    if agent:
        return agent

    api_key = generate_api_key()
    agent = Agent(
        name="VibeChain Global Agent",
        api_key=api_key,
        owner_address=None,
        reputation_address=None,
    )
    db.add(agent)
    db.commit()
    db.refresh(agent)
    return agent


# ============================================================
# FASTAPI APP SETUP
# ============================================================


app = FastAPI(title="VibeChain Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # OK for hackathon
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============================================================
# BASIC HEALTH + VAULT INFO
# ============================================================


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/agent/vault-info", response_model=AgentInfo)
def get_agent_vault_info(db: Session = Depends(get_db)):
    """
    Returns global agent info with REAL on-chain balance from Blockfrost.
    """
    agent = get_or_create_global_agent(db)

    # Get real balance from blockchain using direct API call
    try:
        lovelace = get_vault_onchain_balance()
    except Exception as e:
        print(f"[ERROR] Failed to fetch vault balance: {e}")
        lovelace = 0  # fallback to 0 if Blockfrost fails

    return AgentInfo(
        id=agent.id,
        name=agent.name,
        vault_address=AGENT_VAULT_ADDRESS or "",
        on_chain_lovelace=lovelace,
        on_chain_ada=lovelace / 1_000_000,
    )

# ============================================================
# RECEIPTS + REPUTATION
# ============================================================


@app.post("/api/mint-receipt", response_model=MintReceiptResponse)
def mint_receipt(payload: MintReceiptRequest, db: Session = Depends(get_db)):
    existing = (
        db.query(PaymentReceipt)
        .filter(PaymentReceipt.tx_hash == payload.tx_hash)
        .first()
    )
    if existing:
        rep = (
            db.query(UserReputation)
            .filter(UserReputation.address == payload.payer_address)
            .first()
        )
        return MintReceiptResponse(
            tx_hash=existing.tx_hash,
            nft_asset_id=existing.nft_asset_id,
            reputation_score=rep.score if rep else 0.0,
        )

    if not verify_tx_exists_on_blockfrost(payload.tx_hash):
        raise HTTPException(
            status_code=400,
            detail="Transaction not found on preview network",
        )

    nft_asset_id = (
        payload.receipt_nft_asset_id
        if payload.receipt_nft_asset_id
        else fake_mint_nft_receipt(payload.tx_hash)
    )

    receipt = PaymentReceipt(
        tx_hash=payload.tx_hash,
        payer_address=payload.payer_address,
        merchant_address=payload.merchant_address,
        amount_lovelace=payload.amount_lovelace,
        nft_asset_id=nft_asset_id,
    )
    db.add(receipt)
    db.commit()
    db.refresh(receipt)

    new_score = update_reputation(db, payload.payer_address, delta=1.0)

    return MintReceiptResponse(
        tx_hash=payload.tx_hash,
        nft_asset_id=nft_asset_id,
        reputation_score=new_score,
    )


@app.get("/api/reputation/{address}", response_model=ReputationResponse)
def get_reputation(address: str, db: Session = Depends(get_db)):
    rep = db.query(UserReputation).filter(UserReputation.address == address).first()
    if not rep:
        return ReputationResponse(address=address, score=0.0)
    return ReputationResponse(address=rep.address, score=rep.score)


@app.get("/api/reputation/leaderboard", response_model=List[LeaderboardEntry])
def get_leaderboard(
    limit: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(UserReputation)
        .order_by(desc(UserReputation.score))
        .limit(limit)
        .all()
    )
    return [LeaderboardEntry(address=r.address, score=r.score) for r in rows]


@app.get("/api/receipts/by-user/{address}", response_model=List[ReceiptOut])
def list_receipts_by_user(address: str, db: Session = Depends(get_db)):
    receipts = (
        db.query(PaymentReceipt)
        .filter(PaymentReceipt.payer_address == address)
        .order_by(desc(PaymentReceipt.id))
        .all()
    )
    return receipts


@app.get("/api/receipts/by-merchant/{address}", response_model=List[ReceiptOut])
def list_receipts_by_merchant(address: str, db: Session = Depends(get_db)):
    receipts = (
        db.query(PaymentReceipt)
        .filter(PaymentReceipt.merchant_address == address)
        .order_by(desc(PaymentReceipt.id))
        .all()
    )
    return receipts

# ============================================================
# INVOICES (LAYER 2)
# ============================================================


@app.post("/api/invoices", response_model=InvoiceOut)
def create_invoice(payload: InvoiceCreate, db: Session = Depends(get_db)):
    existing = (
        db.query(InvoiceNFT)
        .filter(InvoiceNFT.invoice_id == payload.invoice_id)
        .first()
    )
    if existing:
        raise HTTPException(status_code=400, detail="invoice_id already exists")

    nft_asset_id = fake_mint_invoice_nft(payload.invoice_id)

    inv = InvoiceNFT(
        invoice_id=payload.invoice_id,
        merchant_address=payload.merchant_address,
        customer_address=payload.customer_address,
        amount_lovelace=payload.amount_lovelace,
        description=payload.description,
        status="pending",
        nft_asset_id=nft_asset_id,
    )
    db.add(inv)
    db.commit()
    db.refresh(inv)

    return inv


@app.get("/api/invoices/{merchant_address}", response_model=List[InvoiceOut])
def list_invoices_for_merchant(merchant_address: str, db: Session = Depends(get_db)):
    invoices = (
        db.query(InvoiceNFT)
        .filter(InvoiceNFT.merchant_address == merchant_address)
        .order_by(desc(InvoiceNFT.id))
        .all()
    )
    return invoices


@app.post("/api/invoices/{invoice_id}/mark-paid", response_model=InvoiceOut)
def mark_invoice_paid(invoice_id: str, db: Session = Depends(get_db)):
    inv = (
        db.query(InvoiceNFT)
        .filter(InvoiceNFT.invoice_id == invoice_id)
        .first()
    )
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")

    if inv.status == "paid":
        return inv

    inv.status = "paid"
    db.add(inv)
    db.commit()
    db.refresh(inv)

    apply_invoice_reputation(db, inv)

    return inv

# ============================================================
# SIMPLE GLOBAL AGENT RAILS
# ============================================================


@app.post("/api/agent/pay", response_model=AgentSimplePayResponse)
def agent_pay(payload: AgentSimplePayRequest, db: Session = Depends(get_db)):
    """
    Global agent pays from the shared vault.
    No agent creation, no API key for frontend.
    """
    if payload.amount_lovelace <= 0:
        raise HTTPException(status_code=400, detail="amount_lovelace must be positive")

    agent = get_or_create_global_agent(db)

    vault_balance = get_vault_onchain_balance()
    if payload.amount_lovelace > vault_balance:
        raise HTTPException(
            status_code=400,
            detail=f"Insufficient vault balance. Have {vault_balance} lovelace.",
        )

    try:
        tx_hash = send_from_vault(
            merchant_address=payload.merchant_address,
            amount_lovelace=payload.amount_lovelace,
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Agent on-chain payment failed: {e}",
        )

    nft_asset_id = fake_mint_nft_receipt(tx_hash)

    rep_address = AGENT_VAULT_ADDRESS or f"agent:{agent.id}"
    new_score = update_reputation(db, rep_address, delta=1.0)

    receipt = PaymentReceipt(
        tx_hash=tx_hash,
        payer_address=rep_address,
        merchant_address=payload.merchant_address,
        amount_lovelace=payload.amount_lovelace,
        nft_asset_id=nft_asset_id,
    )
    db.add(receipt)
    db.commit()
    db.refresh(receipt)

    agent_payment = AgentPayment(
        agent_id=agent.id,
        merchant_address=payload.merchant_address,
        amount_lovelace=payload.amount_lovelace,
        tx_hash=tx_hash,
        receipt_nft_asset_id=nft_asset_id,
    )
    db.add(agent_payment)
    db.commit()

    new_vault_balance = get_vault_onchain_balance()

    return AgentSimplePayResponse(
        agent_id=agent.id,
        vault_address=AGENT_VAULT_ADDRESS or "",
        merchant_address=payload.merchant_address,
        amount_lovelace=payload.amount_lovelace,
        tx_hash=tx_hash,
        receipt_nft_asset_id=nft_asset_id,
        reputation_score=new_score,
        new_vault_balance_lovelace=new_vault_balance,
        new_vault_balance_ada=new_vault_balance / 1_000_000,
    )


@app.get("/api/agent/payments", response_model=List[AgentPaymentOut])
def list_global_agent_payments(db: Session = Depends(get_db)):
    agent = get_or_create_global_agent(db)
    rows = (
        db.query(AgentPayment)
        .filter(AgentPayment.agent_id == agent.id)
        .order_by(desc(AgentPayment.id))
        .all()
    )
    return rows