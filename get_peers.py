
import urllib.parse
import urllib.request
import urllib.error
import hashlib
import os

from parser import bencode, bdecode


def get_peers_from_tracker(
    torrent_file_path,
    port=6881,
    numwant=50,
    disk_manager=None,
    peer_id=None
):

    # Read and decode the torrent file
    with open(torrent_file_path, 'rb') as f:
        torrent_data = f.read()

    decoded = bdecode(torrent_data)

    # Extract tracker URL
    if b'announce' not in decoded:
        raise ValueError("Torrent file missing 'announce' key")

    announce_url = decoded[b'announce'].decode('utf-8')

    info = decoded[b'info']

    # Re-encode info to calculate info_hash
    info_bencoded = bencode(info)
    info_hash = hashlib.sha1(info_bencoded).digest()

    # Calculate the number of bytes remaining
    if disk_manager is not None:

        # Account for previously downloaded pieces
        left = disk_manager.remaining_bytes()

    else:

        # Single-file torrent
        if b'length' in info:
            left = info[b'length']

        # Multi-file torrent
        elif b'files' in info:
            left = sum(f[b'length'] for f in info[b'files'])

        else:
            raise ValueError(
                "Invalid info dictionary: missing 'length' or 'files'"
            )

    # Generate a peer ID only if one was not provided
    if peer_id is None:
        peer_id_prefix = b'-PY0001-'

        peer_id = peer_id_prefix + os.urandom(
            20 - len(peer_id_prefix)
        )

    # Validate peer ID
    if len(peer_id) != 20:
        raise ValueError("Peer ID must be exactly 20 bytes")

    # Prepare parameters for the announce request
    params = {
        'info_hash': info_hash,
        'peer_id': peer_id,
        'port': port,
        'uploaded': 0,
        'downloaded': 0,
        'left': left,
        'compact': 1,
        'event': 'started',
        'numwant': numwant
    }

    # URL-encode parameters
    query_parts = []

    for key, val in params.items():

        if isinstance(val, bytes):

            # Encode binary values such as info_hash and peer_id
            encoded_val = urllib.parse.quote(val, safe='')

            query_parts.append(f"{key}={encoded_val}")

        else:

            # Encode regular values
            encoded_val = urllib.parse.quote(str(val), safe='')

            query_parts.append(f"{key}={encoded_val}")

    query_string = '&'.join(query_parts)

    # Build the full announce URL
    if '?' in announce_url:
        full_url = announce_url + '&' + query_string
    else:
        full_url = announce_url + '?' + query_string

    print(f"Announce URL: {announce_url}")
    print(f"Remaining bytes: {left}")

    if disk_manager is not None:
        print(
            f"Recovered pieces: "
            f"{len(disk_manager.completed_pieces)}"
            f"/{disk_manager.num_pieces}"
        )

    # Send HTTP GET request
    req = urllib.request.Request(full_url)

    req.add_header(
        'User-Agent',
        'Python-BitTorrent-Client/1.0'
    )

    try:

        with urllib.request.urlopen(req, timeout=10) as response:
            tracker_data = response.read()

    except urllib.error.HTTPError as e:

        error_body = e.read().decode(
            'utf-8',
            errors='ignore'
        )

        raise ValueError(
            f"Tracker returned error: {e.code} - {error_body}"
        )

    except urllib.error.URLError as e:

        raise ConnectionError(
            f"Could not connect to tracker: {e.reason}"
        )

    # Decode the tracker response
    tracker_decoded = bdecode(tracker_data)

    # Check for tracker failure
    if b'failure reason' in tracker_decoded:

        failure = tracker_decoded[b'failure reason'].decode(
            'utf-8',
            errors='replace'
        )

        raise ValueError(f"Tracker failure: {failure}")

    # Ensure the response contains peers
    if b'peers' not in tracker_decoded:
        raise ValueError("Tracker response missing 'peers' key")

    peers_data = tracker_decoded[b'peers']

    # Handle compact and non-compact peer formats
    peers = []

    if isinstance(peers_data, bytes):

        # Compact format:
        # 4 bytes for IP address + 2 bytes for port

        if len(peers_data) % 6 != 0:
            raise ValueError("Invalid compact peers format")

        for i in range(0, len(peers_data), 6):

            ip_bytes = peers_data[i:i + 4]
            port_bytes = peers_data[i + 4:i + 6]

            ip = '.'.join(map(str, ip_bytes))

            port = int.from_bytes(port_bytes, 'big')

            peers.append((ip, port))

    elif isinstance(peers_data, list):

        # Non-compact format:
        # List of dictionaries containing peer information

        for peer_dict in peers_data:

            ip = peer_dict[b'ip'].decode('utf-8')
            port = peer_dict[b'port']

            peers.append((ip, port))

    else:
        raise ValueError("Unknown peers format")

    print(f"Found {len(peers)} peers from tracker")

    return peers


# Example usage
if __name__ == "__main__":

    try:

        peers = get_peers_from_tracker('test.torrent')

        print(f"\nFound {len(peers)} peers from tracker:")

        for ip, port in peers[:10]:
            print(f"  {ip}:{port}")

        if len(peers) > 10:
            print(f"  ... and {len(peers) - 10} more")

    except Exception as e:

        print(f"Error: {e}")

        import traceback
        traceback.print_exc()
