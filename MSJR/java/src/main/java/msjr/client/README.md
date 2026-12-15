# MineScript 26.4 client adapter

`Minecraft264ClientService` implements the core `ClientService` seam. Every request carries the runtime session ID; each session owns its counters, bounded client queue and render batches. The service retains only immutable Minecraft-independent render values and never retains module objects, class loaders, or callbacks. `closeSession(sessionId)` cancels queued work and clears that session's render batches.

## Capabilities

| Capability | Arguments | Result |
| --- | --- | --- |
| `client.version.v1` | none | Adapter and Minecraft version |
| `client.metrics.v1` | none | Per-session calls, failures, pending queue, latency and render batch counts |
| `player.snapshot.v1` | none | Immutable position, velocity, yaw and pitch snapshot |
| `world.snapshot.blocks.v1` | six inclusive integer bounds | Java-side block IDs, properties, loaded flags and collision boxes |
| `render.lines.v1` | line sequence, lifetime ms | Accepted line count and expiry |
| `render.batch.create.v1` | command sequence, lifetime ms | Session-scoped batch ID and expanded primitive count |
| `render.batch.visibility.v1` | batch ID, boolean | Visibility for future flushes |
| `render.batch.renew.v1` | batch ID, lifetime ms | New expiry from the current time |
| `render.batch.flush.v1` | batch ID | `submitted`, `hidden` or `expired` status |
| `render.batch.delete.v1` | batch ID | Whether the batch record was removed |

The service accepts nested Java `List<?>` and `Object[]` values recursively. Line entries use `[x1,y1,z1,x2,y2,z2,argb]`. Colors accept signed or unsigned 32-bit ARGB integer values.

### Render batch commands

Each command is a sequence whose first value is its name:

| Command | Remaining fields |
| --- | --- |
| `line` | `x1,y1,z1,x2,y2,z2,argb` |
| `cuboid` | `minX,minY,minZ,maxX,maxY,maxZ,argb` |
| `surface` | four ordered vertices as twelve coordinates, then `argb` |
| `label` | `x,y,z,text,argb,scale` |
| `waypoint` | `x,y,z,text,argb`; draws a cuboid marker and optional label |
| `path` | point sequence `[[x,y,z], ...]`, then `argb`; expands to adjacent line segments |

For example, the payload to `render.batch.create.v1` is `[[["cuboid",0,64,0,1,66,1,4294901760],["label",0,67,0,"start",4294967295,1.0]],1500]`. Coordinates must be finite and within ±30,000,000. Labels are limited to 256 characters and scale 0.1–10. A batch lifetime is 1–5,000 ms; at most 1,024 expanded primitives and 128 live batch records are allowed per session.

Visibility affects subsequent flushes. Minecraft 26.4 exposes no removal handle for gizmos already submitted, so hiding or deleting a batch cannot remove an existing render; submitted gizmos expire within the requested lifetime. Expired batch records are pruned on later batch or metrics requests and at session close.

## Threading and bounds

The adapter schedules world work with `Minecraft.execute` and checks `isSameThread()` before reading world/player state or submitting gizmos. A queued request has a 3-second deadline and each session admits at most 16 pending client requests. Global task admission and protocol limits remain the responsibility of `RuntimeBridge`.

World snapshots are capped at 4,096 positions before iteration. Unloaded chunks and out-of-height positions are marked `loaded=false` and are not queried. Collision data is capped at eight AABBs per block. Snapshot records remain Java objects until the caller asks the MineScript bridge to expose their contents. Large consumers should use the bridge's byte-array support instead of making one Python call per block.

## Events, labels and runtime validation

Labels are world-space billboard text, not screen-anchored HUD labels. The adapter does not install Fabric or Minecraft render callbacks because the module's unloadable class loader would be retained by a persistent callback. It also does not advertise Java event subscription or polling capabilities. MineScript's Python `EventQueue` supports context-managed listener removal through `unregister_event_handler`; event use belongs to the Python SDK layer and does not create Java callbacks here.

The named Minecraft 26.4 classes and methods were checked against the local 26.4 client jar with JDK 25 `javap`, including `Level.dimension()` returning `ResourceKey` and `ResourceKey.identifier()`, plus `Gizmos.line`, `cuboid`, `rect` and `billboardText`, `GizmoStyle.strokeAndFill`, text style methods, `GizmoProperties.persistForMillis`, and `Minecraft.collectPerTickGizmos`. Reflective Boolean results are type-checked before unboxing. Offline tests verify the dimension accessor, null-result handling, parsing, session isolation, expiry and cleanup. Live world access and visible rendering still require owner-run in-game validation.
