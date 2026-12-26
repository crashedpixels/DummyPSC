// DummyController for SignalRGB: the lightbar of a PlayStation controller as a device with one light.
// DummyController put this file here. It shows the color while "Color Comes From" is set to SignalRGB there.
// Nothing leaves this PC. https://github.com/crashedpixels/DummyPSC
import udp from "@SignalRGB/udp";

const HOST = "127.0.0.1", PORT = __PORT__;

export function Name() { return "DummyController"; }
export function Version() { return "1.0.0"; }
export function Type() { return "network"; }
export function Publisher() { return "crashedpixels"; }
export function Size() { return [1, 1]; }
export function DefaultPosition() { return [50, 50]; }
export function DefaultScale() { return 8.0; }
export function SubdeviceController() { return false; }
export function ControllableParameters() { return []; }

let socket = null;

export function Initialize() {
	device.setName("Controller Light Bar");
	device.setSize([1, 1]);
	device.setControllableLeds(["Light Bar"], [[0, 0]]);
	socket = udp.createSocket();
	socket.connect(HOST, PORT);
}

export function Render() {
	const [r, g, b] = device.color(0, 0);
	socket.send([0x44, 0x43, r, g, b]);           // "DC" and the color
}

export function Shutdown() {
	if (socket) { socket.close(); }
	socket = null;
}

class LightBar {
	constructor() {
		this.id = "dummycontroller-lightbar";
		this.name = "Controller Light Bar";
		this.ip = HOST;
		this.announced = false;
	}

	update() {
		if (this.announced) { return; }
		this.announced = true;
		service.updateController(this);
		service.announceController(this);
	}
}

export function DiscoveryService() {
	this.Initialize = function () {
		if (service.getController("dummycontroller-lightbar") === undefined) { service.addController(new LightBar()); }
	};
	this.Update = function () {
		for (const c of service.controllers) { if (c.obj && c.obj.update) { c.obj.update(); } }
	};
	this.Discovered = function () {};
	this.Shutdown = function () {};
}
