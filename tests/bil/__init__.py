"""Property + example tests for the BIL request plumbing layer.

Covers the cross-cutting concerns that
:mod:`twitter_clone.bil.plumbing` applies to every outbound BIL request:
auth-token attachment, transport error normalization, and token redaction in
logs.
"""
