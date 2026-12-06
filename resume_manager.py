import hashlib
import os 
from pathlib import Path
from typing import List,Set,Tuple 

class DiskPieceManager:
    def __init__(self, files:List[Tuple[Path,int]],piece_length:int,piece_hashes:List[bytes]):
        # files: list of (path,filesize in bytes) in exact .torrent order
        # piece_length: exact piece size in bytes (from .torrent info ['piece length'])
        # piece_hashes: list of 20 byte sha-1 digests (split from .torrent ino['pieces'])

        self.files=files
        self.piece_length = piece_length
        self.piece_hashes = piece_hashes
        self.total_size = sum(size for _,size in files)
        self.num_pieces = len(piece_hashes)
        self.completed_pieces: Set[int] = set()

        self._prepare_files()
        self.verify_existing_data()

    def _prepare_files(self) -> None:

        for path, size in self.files:

            path.parent.mkdir(
                parents=True,
                exist_ok=True
            )

            if not path.exists():

                with open(path, "wb") as f:
                    f.truncate(size)

            elif path.stat().st_size != size:

                with open(path, "r+b") as f:
                    f.truncate(size)

    def _read_stream_range(self, offset: int, length: int)->bytes:
        # Read "length" bytes across one or more contiguos torrent files
        buf = bytearray()
        remaining = length
        cursor = 0

        for path,size in self.files:
            file_end = cursor+size
            if offset<file_end and remaining>0:
                local_offset=max(0, offset-cursor)
                to_read = min(remaining,size-local_offset)
                with open(path,"rb") as f:
                    f.seek(local_offset)
                    buf.extend(f.read(to_read))
                offset+=to_read
                remaining-=to_read
            cursor=file_end
        return bytes(buf)

    def _write_stream_range(self, offset: int, data: bytes)->None:
        # write 'data' across one or more .torrent files at 'offset'
        pos,cursor=0,0
        for path,size in self.files:
            file_end = cursor+size
            if offset<file_end and pos<len(data):
                local_offset = max(0,offset-cursor)
                to_write = min(len(data)-pos,size-local_offset)
                with open(path,"r+b") as f:
                    f.seek(local_offset)
                    f.write(data[pos:pos+to_write])
                    f.flush()
                    os.fsync(f.fileno())
                offset+=to_write 
                pos+=to_write 
            cursor = file_end

    def expected_piece_size(self, index:int)->int:
        if index==self.num_pieces-1:
            rem=self.total_size%self.piece_length
            return rem if rem!=0 else self.piece_length
        return self.piece_length

    def verify_existing_data(self)->None:
        # scan disk on startup to verify how much of the torrent (how much of the pieces) has already been downloaded
        self.completed_pieces.clear()
        for idx in range(self.num_pieces):
            offset=idx*self.piece_length
            size=self.expected_piece_size(idx)
            chunk = self._read_stream_range(offset,size)
            if len(chunk)==size and hashlib.sha1(chunk).digest()==self.piece_hashes[idx]:
                self.completed_pieces.add(idx)

    def commit_piece(self, index: int, piece_data: bytes) -> bool:

        if not 0 <= index < self.num_pieces:
            return False

        if len(piece_data) != self.expected_piece_size(index):
            return False

        if hashlib.sha1(piece_data).digest() != self.piece_hashes[index]:
            return False

        self._write_stream_range(
            index * self.piece_length,
            piece_data
        )

        self.completed_pieces.add(index)

        return True

    def missing_pieces(self)->list[int]:
        return [i for i in range(self.num_pieces) if i not in self.completed_pieces]

    def to_bitfield_bytes(self)->bytes:
        # build the bittorrent wire BITFIELD payload for peer handshakes
        num_bytes = (self.num_pieces+7)//8
        bitfield = bytearray(num_bytes)
        for idx in self.completed_pieces:
            bitfield[idx//8] |=1<<(7-(idx%8))
        return bytes(bitfield)

    def downloaded_bytes(self) -> int:

        return sum(
            self.expected_piece_size(index)
            for index in self.completed_pieces
        )


    def remaining_bytes(self) -> int:

        return self.total_size - self.downloaded_bytes()
