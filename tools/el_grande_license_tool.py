#!/usr/bin/env python3
"""Offline Vendor License Minting Tool for El Grande ($99.99 One-Time Licenses).

KEEP THIS TOOL AND YOUR PRIVATE SEED FILE STRICTLY OFFLINE.
This file lives in `tools/` and is NOT packaged into customer `.deb` releases.

Usage:
  1. Generate your vendor Ed25519 keypair once:
       python3 tools/el_grande_license_tool.py --init-keys
     Copy the printed VENDOR PUBLIC KEY HEX into `DEFAULT_VENDOR_PUBLIC_KEY_HEX`
     in `integrations/all_by_devoll/license_guard.py` before building your `.deb`.

  2. Mint a hardware-bound one-time license key for a buyer's Machine ID:
       python3 tools/el_grande_license_tool.py --mint \
         --machine-id ELG-HW-1A2B-3C4D-5E6F-7A8B \
         --customer "Joe's Auto Repair" \
         --order "ORD-2026-0042"

  3. Verify a license key locally:
       python3 tools/el_grande_license_tool.py --verify "ELG1...." \
         --machine-id ELG-HW-1A2B-3C4D-5E6F-7A8B
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations" / "all_by_devoll"))
import license_guard  # noqa: E402

DEFAULT_SEED_FILE = Path.home() / ".el-grande-vendor" / "vendor_private.seed"


def cmd_init_keys(seed_path: Path, force: bool) -> int:
    if seed_path.exists() and not force:
        print(f"ERROR: Private seed already exists at {seed_path}. Use --force to overwrite.", file=sys.stderr)
        return 1
    seed_bytes = secrets.token_bytes(32)
    pub_bytes = license_guard.ed25519_public_key(seed_bytes)
    seed_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(seed_path.parent, 0o700)
    seed_path.write_text(seed_bytes.hex() + "\n", encoding="utf-8")
    os.chmod(seed_path, 0o600)
    print("Vendor Ed25519 keypair generated successfully.")
    print(f"PRIVATE SEED SAVED (KEEP OFFLINE & BACKED UP): {seed_path}")
    print(f"PUBLIC KEY HEX (put in license_guard.py DEFAULT_VENDOR_PUBLIC_KEY_HEX):\n{pub_bytes.hex()}")
    return 0


def cmd_mint(seed_path: Path, machine_id: str, customer: str, order_id: str) -> int:
    if not seed_path.is_file():
        print(f"ERROR: Private seed not found at {seed_path}. Run --init-keys first.", file=sys.stderr)
        return 1
    seed_hex = seed_path.read_text(encoding="utf-8").strip()
    key = license_guard.mint_license_key(
        seed_hex,
        target_machine_id=machine_id,
        licensee=customer,
        order_id=order_id,
    )
    print(key)
    return 0


def cmd_verify(license_key: str, machine_id: str, pubkey_hex: str) -> int:
    pub = bytes.fromhex(pubkey_hex.strip()) if pubkey_hex else license_guard.vendor_public_key_bytes()
    res = license_guard.verify_license_key(
        license_key,
        expected_machine_id=machine_id.strip().upper() if machine_id else None,
        public_key_bytes=pub,
    )
    print(res)
    return 0 if res["ok"] else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="El Grande offline vendor license tool")
    ap.add_argument("--seed-file", default=str(DEFAULT_SEED_FILE), help="Path to vendor private seed file")
    ap.add_argument("--init-keys", action="store_true", help="Generate vendor Ed25519 keypair")
    ap.add_argument("--force", action="store_true", help="Overwrite existing private seed")
    ap.add_argument("--mint", action="store_true", help="Mint a hardware-bound one-time license key")
    ap.add_argument("--verify", default="", help="Verify a license key string")
    ap.add_argument("--machine-id", default="", help="Customer Machine ID (ELG-HW-XXXX-XXXX-XXXX-XXXX)")
    ap.add_argument("--customer", default="", help="Customer / business name")
    ap.add_argument("--order", default="", help="Order / receipt reference")
    ap.add_argument("--pubkey-hex", default="", help="Optional Ed25519 public key hex override for --verify")
    args = ap.parse_args()
    seed_path = Path(args.seed_file)

    if args.init_keys:
        return cmd_init_keys(seed_path, args.force)
    if args.mint:
        return cmd_mint(seed_path, args.machine_id, args.customer, args.order)
    if args.verify:
        return cmd_verify(args.verify, args.machine_id, args.pubkey_hex)
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
