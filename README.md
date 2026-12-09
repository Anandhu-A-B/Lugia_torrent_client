# Lugia Torrent Client

A Python-based BitTorrent client built from scratch using `asyncio` and standard library networking/hashing primitives.

> **Note:** This project is currently under active development.

## Resumable Downloads

The client supports **resuming interrupted or partially completed downloads** from pieces already saved on disk:

- On startup, `DiskPieceManager` (`resume_manager.py`) pre-allocates the target file(s) and scans any existing data on disk.
- Every piece is read across the contiguous file stream and verified against its expected 20-byte SHA-1 hash from the `.torrent` metadata.
- Validated pieces are recorded in `completed_pieces`, so the client skips them and only requests `missing_pieces()` from peers.
- The tracker announce request (`get_peers.py`) uses `disk_manager.remaining_bytes()` for the `left` parameter, and `main.py` exits early if all pieces are already verified.
- Each newly downloaded piece is SHA-1 verified and flushed (`os.fsync`) to disk immediately upon completion, preserving progress if the download is interrupted (e.g., via `Ctrl+C`).

## Implementation Details

### Project Structure

| File | Role |
| :--- | :--- |
| `main.py` | Entry point; locates the `.torrent` file in `torrent_file/`, initializes `TorrentDownloader`, checks if the download is already complete, fetches peers from the tracker, and runs the async download loop. |
| `parser.py` | Implements `bdecode` and `bencode` for parsing `.torrent` metadata and tracker responses, and re-encoding the `info` dictionary. |
| `hashing.py` | Standalone utility (`calculate_info_hash`) for computing the SHA-1 `info_hash` of a `.torrent` file. |
| `get_peers.py` | Contacts HTTP/HTTPS and UDP (BEP 15) trackers (`get_peers_from_tracker`), falls back across `announce` and `announce-list` URLs, and parses compact (6-byte IPv4+port) and non-compact peer lists. |
| `connect_to_peers_async.py` | Core asynchronous download engine (`AsyncBitTorrentPeer`, `TorrentDownloader`, `download_piece_from_peer`) managing concurrent peer connections and piece distribution. |
| `resume_manager.py` | `DiskPieceManager` for file pre-allocation, multi-file contiguous byte-range I/O, startup SHA-1 verification, piece commits, and bitfield generation. |
| `connect_to_peer.py` | Synchronous single-peer prototype (`BitTorrentPeer`) implementing the basic BitTorrent wire protocol. |

### Architecture & Workflow

1. **Torrent Parsing & Info Hash (`parser.py`)**
   - `.torrent` files are decoded with `bdecode`.
   - The `info` dictionary is re-encoded with `bencode` (with sorted dictionary keys as required by BitTorrent) and hashed with SHA-1 to produce the 20-byte `info_hash`.

2. **Disk & Resume Management (`resume_manager.py`)**
   - Supports both single-file (`info['length']`) and multi-file (`info['files']`) torrents.
   - `TorrentDownloader` validates that all resolved output paths remain within the `output_dir` directory.
   - `DiskPieceManager` treats the torrent's files as a single contiguous byte stream (`_read_stream_range` and `_write_stream_range`), allowing pieces that span file boundaries to be read, verified, and written seamlessly.
   - `verify_existing_data()` checks all pieces on initialization; `commit_piece()` validates piece length and SHA-1 digest before writing and calling `os.fsync()`.

3. **Tracker Discovery (`get_peers.py`)**
   - `get_tracker_urls()` collects the primary `announce` URL and any backup tiers from `announce-list`, deduplicating them in order.
   - `get_peers_from_tracker()` iterates through the available trackers until a non-empty, deduplicated list of `(ip, port)` tuples is returned, using `info_hash`, `peer_id` (`-PY0001-` + 12 random bytes), `port=6881`, `left`, `compact=1`, `event=started`, and `numwant=50`.
   - **HTTP/HTTPS trackers (`get_http_peers`)**: Sends an HTTP `GET` request, decodes the bencoded response, and parses either compact (`parse_compact_peers`) or non-compact peer lists.
   - **UDP trackers (`get_udp_peers`, BEP 15)**: Performs the two-step UDP connect and announce handshake over `SOCK_DGRAM`, validates transaction IDs and action codes (`validate_udp_response`), and unpacks compact peer addresses.

4. **Asynchronous Peer Wire Protocol (`connect_to_peers_async.py`)**
   - `TorrentDownloader` spawns up to `max_peers` (default `50` in `main.py`) concurrent `peer_worker` tasks.
   - Each `AsyncBitTorrentPeer` performs the 68-byte BitTorrent handshake (`BitTorrent protocol` + reserved bytes + `info_hash` + `peer_id`), waits for the peer's `bitfield` (message ID `5`), sends `interested` (ID `2`), and waits to be unchoked (ID `1`).
   - Piece selection is coordinated across workers using per-piece `asyncio.Lock` instances and a `pieces_in_progress` set so multiple peers do not download the same piece simultaneously.
   - Pieces are requested in 16 KiB (`16384` bytes) blocks (message ID `6`), assembled by block offset, verified, and committed to disk.

## Usage

1. Place a `.torrent` file inside the `torrent_file/` directory.
2. Run the client:
   ```bash
   python main.py
   ```
3. Downloaded files are written to the `downloads/` directory. If interrupted, re-running `python main.py` will verify existing pieces and resume from where it left off.
