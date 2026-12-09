# Installing Logline

Logline is one program, the server, that runs on a computer on board. Everything else
happens in a web browser on any device on the boat's network. Pick one way to install
it:

| | For | Needs |
|---|---|---|
| [Install script](#install-script-raspberry-pi-linux-macos) | a Raspberry Pi or Linux computer on board, macOS | Python 3.12+ or [uv](https://docs.astral.sh/uv/) |
| [pipx](#pipx) | if you already use pipx | Python 3.12+ |
| [Docker](#docker) | trying it out, or servers that already run Docker | Docker |
| [From source](#from-source) | changing Logline | Python 3.12+, git |

Just want a look? The [browser demo](https://neumi.github.io/logline/demo/) needs no
installation at all.

## Install script (Raspberry Pi, Linux, macOS)

```bash
curl -fsSL https://raw.githubusercontent.com/Neumi/logline/main/scripts/install.sh | bash
```

The script ([read it first](../scripts/install.sh) if you like) installs the latest
release for your user only. Nothing goes in system folders, and you don't need sudo.
It puts:

- Logline in `~/.local/share/logline`, with its own Python environment,
- the `logline` command in `~/.local/bin`,
- a starter setup in `~/logline`: `simulator.toml` (a simulated boat), `logline.toml`
  (your boat) and `library/` (boat setups). Your data goes into `~/logline/data/`.

Running it again updates Logline and keeps your setup. To install a given version, add
`-s -- --version 0.2.0` after `bash`.

**Raspberry Pi:** Raspberry Pi OS based on Debian 13 (Trixie) has Python 3.13, so it
works as it is. On older systems (Bookworm, Python 3.11), install uv first and the
script uses it to get a newer Python:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

A Raspberry Pi 3 or newer is enough. Logline is light, but the history and depth data
grow on the SD card, so use a good card (or an SSD).

### Start at boot

```bash
curl -fsSL https://raw.githubusercontent.com/Neumi/logline/main/scripts/install.sh | bash -s -- --service
```

This adds a systemd user service that runs `logline run -c ~/logline/logline.toml`. For
it to start without anyone logging in, run this once:

```bash
sudo loginctl enable-linger $USER
```

Useful commands: `systemctl --user status logline`, `systemctl --user restart logline`,
and `journalctl --user -u logline -f` for the log.

## pipx

```bash
pipx install https://github.com/Neumi/logline/releases/download/vVERSION/logline-VERSION-py3-none-any.whl
```

```bash
pipx inject logline pyserial-asyncio
```

Replace `VERSION` with the number of the [latest release](https://github.com/Neumi/logline/releases)
(the second command adds serial port support). Then:

```bash
logline init ~/logline
```

## Docker

```bash
docker run --rm -p 5051:5051 ghcr.io/neumi/logline
```

This starts a simulated boat on http://localhost:5051. For your boat, keep the setup
and data in a volume and pass the serial adapter through:

```bash
docker run -d --name logline --restart unless-stopped -p 5051:5051 -p 10110:10110/udp -v logline:/logline -e LOGLINE_CONFIG=/logline/logline.toml --device /dev/ttyUSB0 ghcr.io/neumi/logline
```

The first start writes the starter setup into the volume. Edit `logline.toml` there
(`docker run --rm -it -v logline:/logline alpine vi /logline/logline.toml`), or change
the sources afterwards in the browser. The images are for amd64 and arm64 (Raspberry Pi
with a 64-bit OS).

## From source

```bash
git clone https://github.com/Neumi/logline && cd logline
python -m venv .venv && . .venv/bin/activate
pip install -e ".[serial,dev]"
logline run -c config/simulator.toml
```

## After installing

1. Try it: run `logline run -c ~/logline/simulator.toml` and open http://127.0.0.1:5051.
   That is a setup with simulated instruments, not a special mode: see
   [Two setups](using.md#two-setups-simulated-instruments-and-your-boat).
2. Set up your boat: see [First steps](using.md). In short, edit
   `~/logline/logline.toml` (it is commented), run
   `logline check-config -c ~/logline/logline.toml`, then
   `logline run -c ~/logline/logline.toml`.
3. On a phone or tablet, open `http://<the computer's address>:5051`, for example
   `http://raspberrypi.local:5051`. `logline.toml` listens on the whole network
   (`host = "0.0.0.0"`). Only do that on the boat's own network: Logline has no login.

## Serial adapters on Linux

USB-serial adapters show up as `/dev/ttyUSB0` or `/dev/ttyACM0`. To use them, your user
must be in the `dialout` group:

```bash
sudo usermod -aG dialout $USER
```

Log out and in again afterwards. For names that don't change when you replug, use
`/dev/serial/by-id/…`.

## Uninstall

```bash
systemctl --user disable --now logline 2>/dev/null; rm -rf ~/.local/share/logline ~/.local/bin/logline ~/.config/systemd/user/logline.service
```

Your setup and data stay in `~/logline` until you delete it.
