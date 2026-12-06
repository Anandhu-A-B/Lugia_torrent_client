
import asyncio
from pathlib import Path
from get_peers import get_peers_from_tracker
from connect_to_peers_async import TorrentDownloader


async def main():
    """
    torrent_file = (
        'Steins;Gate Complete Collection 1080p 10Bit '
        'BDRip Dual-Audio Opus 5.1 X265 [NRN].torrent'
    )
    """
    torrent_dir = Path(__file__).resolve().parent/"torrent_file"
    torrent_files = list(torrent_dir.glob("*.torrent"))
    if not torrent_files:
        print("No torrent file found in torrent_file directory")
        return
    torrent_file = str(torrent_files[0])
    output_dir = "downloads"

    # Initialize downloader before contacting tracker
    downloader = TorrentDownloader(
        torrent_file_path=torrent_file,
        peers=[],
        output_dir=output_dir,
        max_peers=50
    )

    # Check if download is already complete
    if downloader.disk_manager.remaining_bytes() == 0:
        print("All files have already been downloaded!")
        return

    # Get peers from tracker
    peers = get_peers_from_tracker(
        torrent_file,
        disk_manager=downloader.disk_manager,
        peer_id=downloader.peer_id
    )

    if len(peers) == 0:
        print("No peers found in tracker. Exiting...")
        return

    # Assign peers to downloader
    downloader.peers = peers

    # Start downloading
    success = await downloader.download()

    if success:
        print("Download successful!")

    else:
        print("Download incomplete. Progress saved.")


if __name__ == "__main__":

    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        print("\nDownload interrupted by user")
        print("Verified pieces are saved to disk.")
