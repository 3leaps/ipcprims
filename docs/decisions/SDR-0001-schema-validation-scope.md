# SDR-0001: Schema Validation at IPC Boundary

**Status**: Accepted
**Date**: 2026-02-06
**Deciders**: Architecture Council

## Context

ipcprims serves as the local IPC substrate where the IPC boundary is a primary security enforcement point. That security model requires:

- All messages validated against JSON Schema on ingress and egress
- `deny_unknown_fields` enforced on all schemas
- No shared memory between processes
- Separate command and data channels
- Deny-by-default for new connection types
- Rate limiting per peer and per message type
- Audit logging of all cross-boundary messages

ipcprims is a general-purpose library. The schema validation design must serve both strict gateway security requirements and the lightweight needs of general consumers.

## Decision

### What Lives in ipcprims

**SchemaRegistry** (ipcprims-schema crate, behind `schema` feature flag):

- Load, compile, and store JSON Schema 2020-12 validators keyed by channel ID
- Validate frame payloads against registered schemas
- Configurable strictness via `RegistryConfig`:

  - `strict_mode: bool` — when true, adds `deny_unknown_fields` semantics (additional properties rejected)
  - `fail_on_missing_schema: bool` — when true, frames on channels without a registered schema are rejected
  - `validate_on_send: bool` — validate outbound frames (default: true when registry attached)
  - `validate_on_recv: bool` — validate inbound frames (default: true when registry attached)

- Integration with `Peer`: when a `SchemaRegistry` is attached to a Peer, validation occurs automatically on send/recv. No registry = no validation overhead.

**Graceful Shutdown Protocol** (ipcprims-peer crate):

- Define CONTROL channel message types: `SHUTDOWN_REQUEST`, `SHUTDOWN_ACK`, `SHUTDOWN_FORCE`
- `Peer::shutdown()` sends SHUTDOWN_REQUEST, waits for ACK (with timeout), then closes
- Generally useful for any IPC consumer, not application-specific

**Ping/Pong Heartbeat** (ipcprims-peer crate):

- Define CONTROL channel message types: `PING`, `PONG`
- Optional keepalive with configurable interval
- `Peer` tracks last heartbeat time, exposes `is_alive()` check
- Generally useful for health monitoring

**Peer Identity in Handshake** (ipcprims-peer crate):

- Extend handshake to carry optional `auth_token` field (opaque bytes)
- Expose `SO_PEERCRED` on Linux via `IpcStream::peer_credentials()` returning (uid, gid, pid)
- These are building blocks; policy enforcement is consumer's responsibility

### What Lives in the Host Application (NOT in ipcprims)

**Rate limiting**: Per-peer, per-message-type rate limiting is application policy. Host gateways wrap ipcprims `Peer` with rate limiting logic. ipcprims provides the send/recv surface; the host decides what's too fast.

**Audit logging**: The host subscribes to ipcprims `tracing` events and routes to its audit trail. ipcprims emits structured `tracing::info!` events on frame send/recv with channel, size, and peer_id fields. The host's subscriber captures these — no special hooks API needed.

**Channel authorization**: The host decides which peers may use which channels. ipcprims negotiates channels in handshake; the host gateway enforces which channels a peer is allowed to request.

**Secrets isolation**: Entirely host scope. ipcprims has no concept of secrets, credentials, or key material (except optional auth_token passthrough in handshake).

**Peer registration and lifecycle policy**: The host manages which services may connect, restart policies, health escalation. ipcprims provides the connection; the host manages the fleet.

### The Boundary Principle

ipcprims provides **mechanisms**. The host application provides **policy**.

| Concern           | ipcprims (mechanism)                           | Host application (policy)                         |
| ----------------- | ---------------------------------------------- | ------------------------------------------------- |
| Schema validation | SchemaRegistry with configurable strictness    | Always strict_mode + fail_on_missing_schema       |
| Authentication    | auth_token in handshake + SO_PEERCRED exposure | Verify token against allowed peers list           |
| Rate limiting     | — (not in scope)                               | Per-peer, per-channel rate limiting               |
| Shutdown          | SHUTDOWN_REQUEST/ACK/FORCE protocol            | Coordinated multi-peer shutdown sequence          |
| Audit             | tracing events on send/recv                    | Subscriber captures to tamper-evident audit trail |
| Channel access    | Negotiate intersection in handshake            | Restrict which channels each peer may request     |

## Consequences

**Positive:**

- ipcprims stays general-purpose — no application-specific policy baked in
- Host applications get the building blocks they need without forking or wrapping awkwardly
- `tracing`-based observability is idiomatic Rust; no custom callback API to maintain
- Schema validation is opt-in (no overhead for consumers who don't need it)

**Negative:**

- Host applications must build their gateway layer on top of ipcprims rather than getting enforcement "for free"
- `strict_mode` with deny_unknown_fields requires careful JSON Schema construction (consumers must understand what it means)

**Risks:**

- If ipcprims tracing events change structure, host audit subscribers may need updates — mitigated by treating event fields as a documented contract

## References

- Local IPC security boundary model and threat model
- Gateway IPC specification
- JSON Schema 2020-12: `additionalProperties: false` for deny_unknown_fields semantics
