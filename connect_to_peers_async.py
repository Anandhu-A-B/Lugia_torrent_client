from pathlib import Path
import os
from resume_manager import DiskPieceManager

import asyncio
import socket
import struct
import hashlib
import time
from parser import bdecode, bencode
from collections import defaultdict

class AsyncBitTorrentPeer:
    """Handles asynchronous communication with a single BitTorrent peer."""
    
    def __init__(self, ip, port, info_hash, peer_id, timeout=10):
        self.ip = ip
        self.port = port
        self.info_hash = info_hash
        self.peer_id = peer_id
        self.timeout = timeout
        self.reader = None
        self.writer = None
        self.choked = True
        self.interested = False
        self.peer_choking = True
        self.peer_interested = False
        self.bitfield = None
        self.connected = False
        
    async def connect(self):
        """Establish TCP connection to peer."""
        try:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(self.ip, self.port),
                timeout=self.timeout
            )
            self.connected = True
            return True
        except Exception as e:
            print(f"Failed to connect to {self.ip}:{self.port} - {e}")
            return False
    
    async def handshake(self):
        """Perform BitTorrent handshake."""
        pstr = b"BitTorrent protocol"
        pstrlen = len(pstr)
        reserved = b'\x00' * 8
        
        handshake_msg = struct.pack("B", pstrlen) + pstr + reserved + self.info_hash + self.peer_id
        
        try:
            self.writer.write(handshake_msg)
            await self.writer.drain()
            
            # Receive handshake response (68 bytes total)
            response = await asyncio.wait_for(
                self.reader.readexactly(68),
                timeout=self.timeout
            )
            
            # Parse response
            resp_pstrlen = response[0]
            resp_pstr = response[1:20]
            resp_info_hash = response[28:48]
            
            # Verify the response
            if resp_pstrlen != 19 or resp_pstr != pstr:
                print(f"Invalid handshake from {self.ip}:{self.port}")
                return False
            
            if resp_info_hash != self.info_hash:
                print(f"Info hash mismatch from {self.ip}:{self.port}")
                return False
            
            print(f"✓ Handshake successful with {self.ip}:{self.port}")
            return True
            
        except Exception as e:
            print(f"Handshake failed with {self.ip}:{self.port} - {e}")
            return False
    
    async def send_interested(self):
        """Send 'interested' message to peer."""
        msg = struct.pack(">IB", 1, 2)
        self.writer.write(msg)
        await self.writer.drain()
        self.interested = True
    
    async def send_request(self, piece_index, begin, length):
        """Request a block from peer."""
        msg = struct.pack(">IBIII", 13, 6, piece_index, begin, length)
        self.writer.write(msg)
        await self.writer.drain()
    
    async def receive_message(self):
        """Receive and parse a message from peer."""
        try:
            # Read message length (4 bytes)
            length_data = await asyncio.wait_for(
                self.reader.readexactly(4),
                timeout=self.timeout
            )
            length = struct.unpack(">I", length_data)[0]
            
            if length == 0:
                return None, None
            
            # Read message ID and payload
            msg_data = await asyncio.wait_for(
                self.reader.readexactly(length),
                timeout=self.timeout
            )
            msg_id = msg_data[0]
            payload = msg_data[1:] if length > 1 else b''
            
            return msg_id, payload
            
        except asyncio.TimeoutError:
            return None, None
        except Exception as e:
            return None, None
    
    def handle_message(self, msg_id, payload):
        """Process received messages."""
        if msg_id is None:
            return None
        
        if msg_id == 0:
            self.peer_choking = True
        elif msg_id == 1:
            self.peer_choking = False
            print(f"✓ {self.ip}:{self.port} unchoked us")
        elif msg_id == 2:
            self.peer_interested = True
        elif msg_id == 3:
            self.peer_interested = False
        elif msg_id == 4:
            piece_index = struct.unpack(">I", payload)[0]
            byte_index = piece_index // 8
            bit_index = 7 - (piece_index % 8)
            if self.bitfield is None:
                self.bitfield = bytearray(byte_index + 1)
            elif isinstance(self.bitfield, bytes):
                self.bitfield = bytearray(self.bitfield)
            if byte_index >= len(self.bitfield):
                self.bitfield.extend(b'\x00' * (byte_index + 1 - len(self.bitfield)))
            self.bitfield[byte_index] |= (1 << bit_index)
        elif msg_id == 5:
            self.bitfield = payload
            print(f"✓ Received bitfield from {self.ip}:{self.port}")
        elif msg_id == 7:
            index = struct.unpack(">I", payload[0:4])[0]
            begin = struct.unpack(">I", payload[4:8])[0]
            block = payload[8:]
            return ('piece', index, begin, block)
        
        return None
    
    def has_piece(self, piece_index):
        """Check if peer has a specific piece."""
        if self.bitfield is None:
            return False
        byte_index = piece_index // 8
        bit_index = 7 - (piece_index % 8)
        if byte_index >= len(self.bitfield):
            return False
        return bool((self.bitfield[byte_index] >> bit_index) & 1)
    
    async def close(self):
        """Close connection to peer."""
        if self.writer:
            self.writer.close()
            await self.writer.wait_closed()
        self.connected = False


async def download_piece_from_peer(peer, piece_index, piece_length, block_size=16384):
    """
    Download a single piece from a peer.
    Returns dict of {offset: block_data} or None if failed.
    """
    if not peer.has_piece(piece_index):
        return None
    
    # Send interested
    if not peer.interested:
        await peer.send_interested()
    
    # Wait for unchoke with timeout
    wait_time = 0
    while peer.peer_choking and wait_time < 5:
        msg_id, payload = await peer.receive_message()
        if msg_id is not None:
            peer.handle_message(msg_id, payload)
        await asyncio.sleep(0.1)
        wait_time += 0.1
    
    if peer.peer_choking:
        return None
    
    # Request all blocks
    blocks_needed = []
    for begin in range(0, piece_length, block_size):
        length = min(block_size, piece_length - begin)
        blocks_needed.append((begin, length))
        await peer.send_request(piece_index, begin, length)
    
    # Collect blocks
    piece_data = {}
    timeout_counter = 0
    max_timeout = 100
    
    while len(piece_data) < len(blocks_needed) and timeout_counter < max_timeout:
        msg_id, payload = await peer.receive_message()
        
        if msg_id is None:
            timeout_counter += 1
            await asyncio.sleep(0.1)
            continue
        
        result = peer.handle_message(msg_id, payload)
        if result and result[0] == 'piece':
            _, idx, begin, block = result
            if idx == piece_index:
                piece_data[begin] = block
                timeout_counter = 0
    
    if len(piece_data) < len(blocks_needed):
        return None
    
    return piece_data



class TorrentDownloader:
    """Manages concurrent downloading from multiple peers."""

    def __init__(self, torrent_file_path, peers, output_dir, max_peers=5):
        self.torrent_file_path = torrent_file_path
        self.peers = peers
        self.max_peers = max_peers

        # Load torrent metadata
        with open(torrent_file_path, 'rb') as f:
            torrent_data = bdecode(f.read())

        self.info = torrent_data[b'info']
        self.info_hash = hashlib.sha1(bencode(self.info)).digest()
        self.piece_length = self.info[b'piece length']

        # Split concatenated hashes into individual 20-byte hashes
        raw_hashes = self.info[b'pieces']

        self.piece_hashes = [
            raw_hashes[i:i + 20]
            for i in range(0, len(raw_hashes), 20)
        ]

        # Build file list
        output_dir = Path(output_dir)
        torrent_name = self.info[b'name'].decode('utf-8')

        files = []

        if b'length' in self.info:
            # Single-file torrent
            file_path = output_dir / torrent_name

            files.append(
                (file_path, self.info[b'length'])
            )

        else:
            # Multi-file torrent
            root_dir = output_dir / torrent_name

            for file_info in self.info[b'files']:

                path_parts = [
                    part.decode('utf-8')
                    for part in file_info[b'path']
                ]

                file_path = root_dir.joinpath(*path_parts)

                files.append(
                    (file_path, file_info[b'length'])
                )

        # Prevent paths from escaping the download directory
        for path, size in files:
            if not path.resolve().is_relative_to(output_dir.resolve()):
                raise ValueError(f"Unsafe torrent path: {path}")

        # Create disk piece manager
        self.disk_manager = DiskPieceManager(
            files,
            self.piece_length,
            self.piece_hashes
        )

        self.total_length = self.disk_manager.total_size
        self.num_pieces = self.disk_manager.num_pieces

        # Generate peer ID
        self.peer_id = b'-PY0001-' + os.urandom(12)

        # Piece coordination
        self.piece_locks = {
            i: asyncio.Lock()
            for i in range(self.num_pieces)
        }

        self.pieces_in_progress = set()
        self.connected_peers = []

        print(f"Torrent: {self.num_pieces} pieces")
        print(f"Total size: {self.total_length} bytes")

        print(
            f"Recovered pieces: "
            f"{len(self.disk_manager.completed_pieces)}"
            f"/{self.num_pieces}"
        )

    async def peer_worker(self, ip, port):

        peer = AsyncBitTorrentPeer(
            ip, port, self.info_hash, self.peer_id
        )

        try:
            if not await peer.connect():
                return

            if not await peer.handshake():
                return

            # Wait for peer's bitfield
            for _ in range(10):

                msg_id, payload = await peer.receive_message()

                if msg_id is not None:
                    peer.handle_message(msg_id, payload)

                if peer.bitfield is not None:
                    break

                await asyncio.sleep(0.1)

            self.connected_peers.append(peer)

            while len(self.disk_manager.completed_pieces) < self.num_pieces:

                piece_idx = None

                # Find a missing piece available from this peer
                for i in self.disk_manager.missing_pieces():

                    if not peer.has_piece(i):
                        continue

                    async with self.piece_locks[i]:

                        if (
                            i not in self.pieces_in_progress
                            and i not in self.disk_manager.completed_pieces
                        ):
                            self.pieces_in_progress.add(i)
                            piece_idx = i
                            break

                if piece_idx is None:

                    # Check if this peer has any remaining pieces
                    if not any(
                        peer.has_piece(i)
                        for i in self.disk_manager.missing_pieces()
                    ):
                        break

                    await asyncio.sleep(1)
                    continue

                try:
                    # Get the expected piece length
                    piece_length = self.disk_manager.expected_piece_size(
                        piece_idx
                    )

                    # Download blocks
                    piece_blocks = await download_piece_from_peer(
                        peer,
                        piece_idx,
                        piece_length
                    )

                    if not piece_blocks:
                        await asyncio.sleep(0.5)
                        continue

                    # Assemble blocks into a complete piece
                    complete_piece = b''.join(
                        piece_blocks[offset]
                        for offset in sorted(piece_blocks.keys())
                    )

                    # Verify and write the piece directly to disk
                    success = self.disk_manager.commit_piece(
                        piece_idx,
                        complete_piece
                    )

                    if success:

                        progress = len(
                            self.disk_manager.completed_pieces
                        )

                        print(
                            f"✓ Piece {piece_idx} downloaded "
                            f"from {ip}:{port} "
                            f"({progress}/{self.num_pieces})"
                        )

                    else:
                        print(
                            f"✗ Piece {piece_idx} failed verification"
                        )

                finally:
                    # Release the piece even if downloading fails
                    self.pieces_in_progress.discard(piece_idx)

        except Exception as e:
            print(f"Error in peer worker {ip}:{port}: {e}")

        finally:
            if peer in self.connected_peers:
                self.connected_peers.remove(peer)

            await peer.close()

    async def download(self):

        # Check if torrent is already complete
        if len(self.disk_manager.completed_pieces) == self.num_pieces:
            print("Torrent is already fully downloaded!")
            return True

        tasks = []

        try:
            # Create worker tasks
            for ip, port in self.peers[:self.max_peers]:

                task = asyncio.create_task(
                    self.peer_worker(ip, port)
                )

                tasks.append(task)

                await asyncio.sleep(0.1)

            # Monitor progress
            while (
                len(self.disk_manager.completed_pieces) < self.num_pieces
                and any(not t.done() for t in tasks)
            ):
                await asyncio.sleep(1)

                completed = len(
                    self.disk_manager.completed_pieces
                )

                print(
                    f"Progress: {completed}/{self.num_pieces} pieces, "
                    f"{len(self.connected_peers)} peers connected"
                )

        finally:
            # Cancel remaining tasks
            for task in tasks:
                if not task.done():
                    task.cancel()

            await asyncio.gather(
                *tasks,
                return_exceptions=True
            )

        # Check completion
        if len(self.disk_manager.completed_pieces) == self.num_pieces:

            print("\n✓ Download complete!")
            return True

        else:

            print(
                f"\nDownload incomplete: "
                f"{len(self.disk_manager.completed_pieces)}"
                f"/{self.num_pieces} pieces"
            )

            print("Progress saved to disk.")
            return False


async def download_from_peers_async(
    torrent_file,
    peers,
    output_dir,
    max_peers=5
):

    downloader = TorrentDownloader(
        torrent_file,
        peers,
        output_dir,
        max_peers
    )

    success = await downloader.download()

    return success


# Example usage
if __name__ == "__main__":
    from get_peers import get_peers_from_tracker

    async def main():

        peers = get_peers_from_tracker('test.torrent')

        print(peers)

        success = await download_from_peers_async(
            'test.torrent',
            peers,
            'downloads',
            max_peers=50
        )

        if success:
            print("Download successful!")
        else:
            print("Download failed or incomplete")

    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        print("\nDownload interrupted by user")
        print("Verified pieces are saved to disk.")
