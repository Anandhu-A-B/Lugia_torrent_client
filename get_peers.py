
import urllib.parse
import urllib.request
import urllib.error
import hashlib
import os
import socket
import struct
import random

from parser import bencode, bdecode


# ==========================================
# Parse compact peer addresses
# ==========================================

def parse_compact_peers(peers_data):

    if len(peers_data) % 6 != 0:
        raise ValueError("Invalid compact peers format")

    peers = []

    for i in range(0, len(peers_data), 6):

        ip = socket.inet_ntoa(peers_data[i:i + 4])

        port = struct.unpack(
            "!H", peers_data[i + 4:i + 6]
        )[0]

        peers.append((ip, port))

    return peers


# ==========================================
# HTTP / HTTPS tracker
# ==========================================

def get_http_peers(announce_url, params):

    query_parts = []

    for key, val in params.items():

        if isinstance(val, bytes):
            encoded_val = urllib.parse.quote(
                val, safe=''
            )
        else:
            encoded_val = urllib.parse.quote(
                str(val), safe=''
            )

        query_parts.append(f"{key}={encoded_val}")

    query_string = '&'.join(query_parts)

    separator = '&' if '?' in announce_url else '?'

    full_url = announce_url + separator + query_string

    req = urllib.request.Request(full_url)

    req.add_header(
        'User-Agent',
        'Python-BitTorrent-Client/1.0'
    )

    try:

        with urllib.request.urlopen(
            req, timeout=10
        ) as response:

            tracker_data = response.read()

    except urllib.error.HTTPError as e:

        error_body = e.read().decode(
            'utf-8', errors='ignore'
        )

        raise ConnectionError(
            f"Tracker HTTP error: {e.code} - {error_body}"
        ) from e

    except urllib.error.URLError as e:

        raise ConnectionError(
            f"Could not connect to tracker: {e.reason}"
        ) from e

    tracker_decoded = bdecode(tracker_data)

    if b'failure reason' in tracker_decoded:

        failure = tracker_decoded[
            b'failure reason'
        ].decode('utf-8', errors='replace')

        raise ConnectionError(
            f"Tracker failure: {failure}"
        )

    if b'peers' not in tracker_decoded:
        raise ValueError("Tracker response missing peers")

    peers_data = tracker_decoded[b'peers']

    # Compact format
    if isinstance(peers_data, bytes):

        return parse_compact_peers(peers_data)

    # Non-compact format
    elif isinstance(peers_data, list):

        peers = []

        for peer in peers_data:

            ip = peer[b'ip'].decode('utf-8')
            port = peer[b'port']

            peers.append((ip, port))

        return peers

    else:
        raise ValueError("Unknown peers format")


# ==========================================
# Validate UDP tracker response
# ==========================================

def validate_udp_response(
    response,
    expected_action,
    transaction_id,
    minimum_length
):

    if len(response) < 8:
        raise ConnectionError(
            "UDP tracker response too short"
        )

    action, received_id = struct.unpack(
        "!II", response[:8]
    )

    if received_id != transaction_id:
        raise ConnectionError(
            "UDP transaction ID mismatch"
        )

    # Action 3 means tracker error
    if action == 3:

        message = response[8:].decode(
            'utf-8', errors='replace'
        )

        raise ConnectionError(
            f"UDP tracker error: {message}"
        )

    if action != expected_action:
        raise ConnectionError(
            f"Unexpected UDP action: {action}"
        )

    if len(response) < minimum_length:
        raise ConnectionError(
            "Incomplete UDP tracker response"
        )


# ==========================================
# UDP tracker (BEP 15)
# ==========================================

def get_udp_peers(announce_url, params):

    parsed = urllib.parse.urlparse(announce_url)

    host = parsed.hostname
    tracker_port = parsed.port

    if not host or not tracker_port:
        raise ValueError("Invalid UDP tracker URL")

    with socket.socket(
        socket.AF_INET,
        socket.SOCK_DGRAM
    ) as sock:

        sock.settimeout(15)

        sock.connect((host, tracker_port))

        # ----------------------------------
        # Step 1: UDP connect request
        # ----------------------------------

        transaction_id = random.getrandbits(32)

        connect_request = struct.pack(
            "!QII",
            0x41727101980,  # Protocol ID
            0,              # Connect action
            transaction_id
        )

        print("Sending UDP connect request...")

        sock.send(connect_request)

        response = sock.recv(65535)

        validate_udp_response(
            response,
            expected_action=0,
            transaction_id=transaction_id,
            minimum_length=16
        )

        connection_id = struct.unpack(
            "!Q", response[8:16]
        )[0]

        print("UDP tracker connection established")

        # ----------------------------------
        # Step 2: UDP announce request
        # ----------------------------------

        transaction_id = random.getrandbits(32)

        event_mapping = {
            'none': 0,
            'completed': 1,
            'started': 2,
            'stopped': 3
        }

        event = event_mapping.get(
            params.get('event', 'none'), 0
        )

        announce_request = struct.pack(
            "!QII20s20sQQQIIIiH",
            connection_id,
            1,                       # Announce action
            transaction_id,
            params['info_hash'],
            params['peer_id'],
            params['downloaded'],
            params['left'],
            params['uploaded'],
            event,
            0,                       # Default IP
            random.getrandbits(32),  # Random key
            params['numwant'],
            params['port']
        )

        print("Sending UDP announce request...")

        sock.send(announce_request)

        response = sock.recv(65535)

        validate_udp_response(
            response,
            expected_action=1,
            transaction_id=transaction_id,
            minimum_length=20
        )

        # ----------------------------------
        # Step 3: Decode announce response
        # ----------------------------------

        (
            action,
            received_id,
            interval,
            leechers,
            seeders
        ) = struct.unpack(
            "!IIIII", response[:20]
        )

        print(f"Tracker interval: {interval} seconds")
        print(f"Seeders: {seeders}")
        print(f"Leechers: {leechers}")

        return parse_compact_peers(response[20:])


# ==========================================
# Extract all available tracker URLs
# ==========================================

def get_tracker_urls(decoded):

    trackers = []

    # Primary tracker
    if b'announce' in decoded:

        trackers.append(
            decoded[b'announce'].decode('utf-8')
        )

    # Additional trackers
    for tier in decoded.get(b'announce-list', []):

        if isinstance(tier, bytes):
            tier = [tier]

        for tracker in tier:

            url = tracker.decode('utf-8')

            if url not in trackers:
                trackers.append(url)

    if not trackers:
        raise ValueError("Torrent file contains no trackers")

    return trackers


# ==========================================
# Main tracker function
# ==========================================

def get_peers_from_tracker(
    torrent_file_path,
    port=6881,
    numwant=50,
    disk_manager=None,
    peer_id=None
):

    # Read torrent file
    with open(torrent_file_path, 'rb') as f:
        torrent_data = f.read()

    decoded = bdecode(torrent_data)

    trackers = get_tracker_urls(decoded)

    info = decoded[b'info']

    # Calculate info hash
    info_bencoded = bencode(info)

    info_hash = hashlib.sha1(
        info_bencoded
    ).digest()

    # Calculate total torrent size
    if b'length' in info:

        total_size = info[b'length']

    elif b'files' in info:

        total_size = sum(
            f[b'length'] for f in info[b'files']
        )

    else:

        raise ValueError(
            "Invalid info dictionary"
        )

    # Account for previously downloaded pieces
    if disk_manager is not None:

        left = disk_manager.remaining_bytes()

    else:

        left = total_size

    # Generate peer ID if necessary
    if peer_id is None:

        peer_id_prefix = b'-PY0001-'

        peer_id = peer_id_prefix + os.urandom(
            20 - len(peer_id_prefix)
        )

    if not isinstance(peer_id, bytes) or len(peer_id) != 20:
        raise ValueError(
            "Peer ID must be exactly 20 bytes"
        )

    # Common parameters for HTTP and UDP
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

    print(f"Available trackers: {len(trackers)}")
    print(f"Remaining bytes: {left}")

    if disk_manager is not None:

        print(
            f"Recovered pieces: "
            f"{len(disk_manager.completed_pieces)}"
            f"/{disk_manager.num_pieces}"
        )

    errors = []
    successful_response = False

    # Try each tracker until peers are found
    for announce_url in trackers:

        print(f"\nAnnounce URL: {announce_url}")

        try:

            scheme = urllib.parse.urlparse(
                announce_url
            ).scheme.lower()

            # UDP tracker
            if scheme == 'udp':

                peers = get_udp_peers(
                    announce_url, params
                )

            # HTTP / HTTPS tracker
            elif scheme in ('http', 'https'):

                peers = get_http_peers(
                    announce_url, params
                )

            else:

                raise ValueError(
                    f"Unsupported tracker protocol: {scheme}"
                )

            successful_response = True

            # Remove duplicate peers
            peers = list(dict.fromkeys(peers))

            print(
                f"Found {len(peers)} peers from tracker"
            )

            if peers:
                return peers

            print("No peers returned. Trying next tracker...")

        except (OSError, ValueError, KeyError, struct.error) as e:

            error = f"{announce_url}: {e}"

            errors.append(error)

            print(f"Tracker failed: {e}")
            print("Trying next tracker...")

    # At least one tracker worked but returned no peers
    if successful_response:

        print("No peers found from available trackers")

        return []

    # All trackers failed
    raise ConnectionError(
        "All trackers failed:\n" + "\n".join(errors)
    )


# ==========================================
# Example usage
# ==========================================

if __name__ == "__main__":

    try:

        peers = get_peers_from_tracker('test.torrent')

        print(f"\nFound {len(peers)} peers:")

        for ip, port in peers[:10]:

            print(f"  {ip}:{port}")

        if len(peers) > 10:

            print(f"  ... and {len(peers) - 10} more")

    except Exception as e:

        print(f"Error: {e}")

        import traceback
        traceback.print_exc()
