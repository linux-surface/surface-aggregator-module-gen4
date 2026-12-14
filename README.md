# Driver for Surface Aggregator Module on 4th Generation Surface Devices

Work in progress. Experimental.

The Surface System Aggregator Module is an embedded controller that can be found on 4th and later generation Microsoft Surface devices.
On 5th and later generation devices, this is already supported via the Surface System Aggregator Module driver at [github.com/linux-surface/surface-aggregator-module][1].
Unfortunately, the interface via which the EC is connected to the host is different for 4th generation devices, specifically, instead of a USART, it is connected via I2C and uses an HID-over-I2C-based protocol.

This repository is intended to eventually provide support for this EC.
At the moment, support is limited to enabling communication via ACPI, which is essential to enabling the discrete GPU.

## Surface Book 1 clipboard detachment (userspace workaround)

Holding the SB1 detach button makes SAM emit a vendor HID input report
`0x24` code `0x02`. The latch only releases after the host registers the
attached base via the VGBI `_DSM` (`dgpu_dsmcall=1`) and answers that
event by powering the dGPU down and sending SAM command 7 ("apps not
present"). Linux does neither by default, so the latch never opens.

[`scripts/sb1-detach-daemon.py`](scripts/sb1-detach-daemon.py) (with
[`scripts/sb1-detach.service`](scripts/sb1-detach.service)) implements
both steps as a root daemon. See the script's docstring for details
and caveats; it was validated on a Surface Book (i7-6600U) with the
dGPU off.

[1]: https://github.com/linux-surface/surface-aggregator-module
