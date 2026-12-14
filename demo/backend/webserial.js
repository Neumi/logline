// A real device on a serial port (USB-to-NMEA adapter, GPS mouse, AIS receiver) through
// the Web Serial API (Chrome, Edge, Opera on desktop). The browser asks the user to pick a
// port once (needs a click: the "Choose serial port" button of the demo banner); later
// page loads find the granted ports again with navigator.serial.getPorts().

export const supported = () => typeof navigator !== "undefined" && "serial" in navigator;

const hex = (n) => (n ?? 0).toString(16).padStart(4, "0");
export const portId = (port) => {
  const i = port.getInfo();
  return i.usbVendorId === undefined ? "serial" : `${hex(i.usbVendorId)}:${hex(i.usbProductId)}`;
};

/** Lets the user pick a port (from a click); returns its id. */
export async function choosePort() {
  if (!supported()) throw new Error("this browser has no Web Serial: use Chrome or Edge on a desktop computer");
  return portId(await navigator.serial.requestPort());
}

export async function grantedPorts() {
  return supported() ? (await navigator.serial.getPorts()).map(portId) : [];
}

// USB vendor ids of the usual serial adapters and receivers, for the port list
const VENDORS = {
  "0403": "FTDI", "067b": "Prolific", "1a86": "WCH (CH340)", "10c4": "Silicon Labs (CP210x)",
  "1546": "u-blox", "2341": "Arduino", "2a03": "Arduino", "303a": "Espressif", "0483": "STMicroelectronics",
  "1d6b": "Linux Foundation", "239a": "Adafruit",
};

/** One port for GET /api/serial-ports, in the shape of sources/serialports.py. */
export function describePort(port) {
  const id = portId(port);
  const info = port.getInfo();
  if (info.usbVendorId === undefined) {
    return { device: id, by_id: null, description: info.bluetoothServiceClassId ? "Bluetooth serial port" : "serial port", hwid: "" };
  }
  const vendor = VENDORS[hex(info.usbVendorId)];
  return { device: id, by_id: null, description: `USB serial${vendor ? `, ${vendor}` : ""}`,
    hwid: `USB VID:PID=${hex(info.usbVendorId).toUpperCase()}:${hex(info.usbProductId).toUpperCase()}` };
}

/** GET /api/serial-ports in the demo: the ports this browser may use, and an entry that
 * asks for another one (picking it is a click, which the browser's chooser needs): its
 * action "request" is POST /api/serial-ports/request. Only the name, not the path: the
 * build puts the demo's base path in front of the paths in the frontend's code, not of
 * paths in API answers. */
export async function listPorts() {
  if (!supported()) return [];
  const ports = (await navigator.serial.getPorts()).map(describePort);
  return [...ports, { action: "request", label: "Allow another port… (the browser asks)" }];
}

export const WEBSERIAL_KIND = {
  title: "serial port in this browser (Web Serial)",
  doc: "A device on a serial port of this computer, through the browser's Web Serial API: a USB-to-NMEA 0183 adapter, a GPS mouse, an AIS receiver. Pick the port in the list (\"Allow another port…\" lets the browser ask for one), or use the button in the demo banner. NMEA 0183 devices mostly send at 4800 baud, AIS receivers at 38400. Use with the nmea parser.",
  properties: {
    port: { type: "string", default: "", "x-choices": "serial-ports", description: "the port's USB vendor:product id (hex), e.g. 067b:2303; empty: the first port allowed" },
    baudrate: { type: "integer", default: 4800, enum: [4800, 9600, 19200, 38400, 57600, 115200] },
  },
};

export class WebSerialSource {
  constructor(config) {
    this.config = config;
    this.options = config.options || {};
    this.port = null;
    this.reader = null;
    this.stopped = false;
    this.info = {};
  }

  /** Reads until stopped; throws on errors (the runtime restarts it). */
  async run(emit) {
    if (!supported()) throw new Error("this browser has no Web Serial: use Chrome or Edge on a desktop computer");
    const want = (this.options.port || "").toLowerCase();
    const ports = await navigator.serial.getPorts();
    this.port = ports.find((p) => !want || portId(p) === want) || null;
    if (!this.port) throw new Error(want ? `serial port ${want} not chosen yet: use "Choose serial port" in the banner` : 'no serial port chosen yet: use "Choose serial port" in the banner');
    const baudRate = this.options.baudrate || 4800;
    await this.port.open({ baudRate });
    this.info = { port: portId(this.port), baudrate: baudRate };
    const decoder = new TextDecoderStream("latin1");
    const closed = this.port.readable.pipeTo(decoder.writable).catch(() => {});
    this.reader = decoder.readable.getReader();
    let buf = "";
    try {
      while (!this.stopped) {
        const { value, done } = await this.reader.read();
        if (done) break;
        buf += value;
        const cut = buf.lastIndexOf("\n");
        if (cut >= 0) {
          const text = buf.slice(0, cut).trim();
          buf = buf.slice(cut + 1);
          if (text) emit(text, new Date());
        }
        if (buf.length > 4096) buf = ""; // no line ends: not text
      }
    } finally {
      try { await this.reader.cancel(); } catch { /* closed already */ }
      await closed;
      try { await this.port.close(); } catch { /* closed already */ }
    }
    if (!this.stopped) throw new Error("the serial port was closed (unplugged?)");
  }

  stop() {
    this.stopped = true;
    this.reader?.cancel().catch(() => {});
  }

  status() { return this.info; }
}
