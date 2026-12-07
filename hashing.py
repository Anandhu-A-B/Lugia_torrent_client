from pathlib import Path
from parser import bdecode,bencode
import hashlib
import pprint

def calculate_info_hash(torrent_file_path):
    with open(torrent_file_path,'rb') as f:
        torrent_data = f.read()


    decoded=bdecode(torrent_data)

    if b'info' not in decoded:
        raise ValueError("Torrent file does not contain 'info' dictionary")
    info_dict=decoded[b'info']
    info_bencoded = bencode(info_dict)
    info_hash=hashlib.sha1(info_bencoded).digest()
    return info_hash

if __name__ == "__main__":
    torrent_dir = Path(__file__).resolve().parent / "torrent_file"
    torrent_files = list(torrent_dir.glob("*.torrent"))
    if not torrent_files:
        print("No torrent file found in torrent_file directory")
    else:
        torrent_file = str(torrent_files[0])
        try:
            info_hash = calculate_info_hash(torrent_file)
            print("info hash:", info_hash.hex())
            print("info hash (raw bytes):", info_hash)
        except ValueError as e:
            print(f"Error {e}")