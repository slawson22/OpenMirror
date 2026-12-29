# LocalLink for Flask

A lightweight, original local PC dashboard and phone browser pairing page. No cloud, accounts, external scripts, databases, or saved screen images.

## Windows quick start

1. Install Python 3.10 or newer from https://www.python.org/downloads/ (enable Add Python to PATH).
2. Extract this ZIP into a folder.
3. Double-click **run-windows.bat**. The first run creates a virtual environment and downloads Flask. After dependencies are installed, you can also start offline with `.venv\Scripts\python.exe app.py`.
4. The PC dashboard opens at **http://127.0.0.1:8081**. If Windows Firewall prompts, allow private networks only, not public networks.
5. Scan the **Scan to connect** QR code with your phone's camera, or type the displayed Wi-Fi address manually. Both devices must be connected to the same trusted LAN. Select the correct Wi-Fi address if multiple adapters are listed. Enter the pairing code, approve on the PC, and tap **Test connection** on the phone. You should see a round-trip time and a ping counter.

The QR image is generated completely offline by Flask. It contains the phone pairing page URL only (never the PIN or credentials). Reload the dashboard if your PC's local IP changes.

If an address is wrong or missing, run `ipconfig` on Windows and use the IPv4 address of the active Wi-Fi or Ethernet adapter: `http://YOUR_PC_IP:8080`. VPNs and guest Wi-Fi client isolation can prevent access.

## macOS quick start (10.15 Catalina or newer)

1. Install Python 3.9 or newer from https://www.python.org/downloads/macos/. Catalina's built-in `python3` is too old for Flask 3.1.
2. For live mirroring and USB, install Homebrew (https://brew.sh), then run `brew install scrcpy android-platform-tools`. Homebrew treats Catalina as unsupported, so this may build from source or fail. If it does, download a scrcpy release for macOS from https://github.com/Genymobile/scrcpy/releases, put the `scrcpy` and `adb` files in a `scrcpy` folder beside `app.py` (or pass `--scrcpy-path` and `--adb-path`), and LocalLink will find them.
3. In Terminal: `cd` to this folder and run `chmod +x run-mac.sh run-usb-only-mac.sh` once, then `./run-mac.sh`. The first run creates `.venv` and installs Flask.
4. The dashboard opens at **http://127.0.0.1:8081**. If macOS asks whether Python may accept incoming connections, choose Allow so phones can reach port 8080. Use `./run-usb-only-mac.sh` for USB-only mode.
5. If macOS blocks a downloaded `scrcpy` or `adb` file as from an unidentified developer, run `xattr -d com.apple.quarantine <file>` on it. To find your Mac's address instead of the dashboard list, run `ipconfig getifaddr en0`.

Everything in the Windows steps below (pairing, ADB pair/connect, live mirror, "Running LocalLink copies") works the same on macOS. Mac support is untested on a real Mac so far.

## True USB loopback

1. Install Android SDK Platform Tools from https://developer.android.com/tools/releases/platform-tools. Add the extracted platform-tools directory to PATH, or put the platform-tools folder beside app.py.
2. On your Android phone, enable Developer options and USB debugging. Connect a data-capable USB cable and approve the **Allow USB debugging** prompt on the phone.
3. For USB-only mode, run **run-usb-only.bat** instead of the regular launcher. The phone server then binds only to 127.0.0.1 and cannot be reached over Wi-Fi.
4. In Command Prompt, navigate to the platform-tools folder if ADB is not in PATH, then run:

```bat
adb devices
adb reverse tcp:8080 tcp:8080
```

5. Select **USB loopback** in the QR address menu and scan the code, or open **http://127.0.0.1:8080** in the phone browser. Enter the PC pairing code, and approve it. If the camera does not open loopback URLs, type the address manually after enabling ADB reverse. ADB forwards requests from the phone's loopback port to the PC's loopback port. If you have multiple devices, use `adb -s SERIAL reverse tcp:8080 tcp:8080`.
6. Clean up when finished: run `adb reverse --remove tcp:8080` (include `-s SERIAL` if needed) and turn off USB debugging if you no longer need it.

## Optional Android screen preview

With ADB authorized and running, click Find devices, choose the phone, and click Start preview in the PC dashboard. Images are requested only while the browser preview is active; each is returned directly to the PC dashboard, not stored or shared to the phone page.

For Android 11+ wireless debugging, connect both devices to your trusted Wi-Fi, enable Wireless debugging in Developer options, and choose Pair device with pairing code. Use the shown pairing endpoint:

```
adb pair PHONE_IP:PAIR_PORT
adb connect PHONE_IP:DEBUG_PORT
adb devices
```

You can also do this from the dashboard: open **Pair or connect over Wi-Fi** in the Android screen preview card, enter the pairing address and six-digit code and click **Pair**, then enter the connect address and click **Connect**. Addresses must be on your local network. Pairing is needed once; the connect port changes whenever Wireless debugging restarts.

The pairing port and debug connection port can differ; use the endpoints shown by the phone. See https://developer.android.com/tools/adb. Do not expose ADB to the internet or use unauthenticated legacy debugging. Disable wireless debugging or forget the PC when no longer needed.

## Live mirror window (scrcpy)

For smooth real-time mirroring, install [scrcpy](https://github.com/Genymobile/scrcpy) (`winget install Genymobile.scrcpy`). LocalLink finds it automatically (project folder, PATH, or the winget packages folder; or pass `--scrcpy-path`). Select the device in the Android screen preview card, optionally tick **View only (no touch control)**, and click **Live mirror window**. Close the window to stop it; stopping LocalLink closes any open mirrors. scrcpy is started with LocalLink's own adb so the wireless connection is kept.

The snapshot preview described next is separate from the live mirror.

This is a low-frame-rate PNG snapshot preview, not a 30 fps WebRTC video stream. Actual rate depends on device, image size, and connection. Audio, touch input, remote control, capture of Android-protected screens and iOS capture are not supported. ADB authorization is independent of browser pairing; a paired browser does not grant screen access. Only preview a device you own or are authorized to view. The connection test itself works without ADB on any modern phone browser.

## Run manually

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py
```

Linux/macOS: replace `.venv\Scripts\python.exe` with `.venv/bin/python`.

Options: `--usb-only`, `--phone-port 8080 --admin-port 8081`, `--adb-path PATH`, `--scrcpy-path PATH`, `--kill-existing`, `--no-browser`.

**Duplicate copies.** Two LocalLink copies on the same ports can both answer (Windows allows shared listeners), so the phone and the dashboard may talk to different copies and pairing never shows up. A new launch now refuses to start if the ports are busy and names the PIDs. Start with `--kill-existing` (for example `run-windows.bat --kill-existing`) to stop other LocalLink copies first. The dashboard's **Running LocalLink copies** card searches for other copies and can kill them. Only processes identified as LocalLink (this project's executable or `app.py` command line, or listening on LocalLink's ports with an `app.py` command line) are ever listed or killed; this copy is never listed, and an unrelated program holding a port is reported but left alone. When changing the phone port, update the ADB reverse command accordingly.

## Security and limits

- PC controls are on a separate loopback-only port, with a per-run API key and host checks. Never forward the PC dashboard port.
- LAN pairing uses plain HTTP and is for trusted Wi-Fi only; it is not encrypted. Use USB-only mode where possible. Never forward ports through your router or expose the app to the internet.
- Six-digit pairing code, per-run session tokens, explicit PC approval, rate limits, idle expiration (15 minutes without phone polling), and manual disconnect. Pairing code rotation cancels pending requests, not approved devices.
- Phone-side actions only check connectivity or disconnect; there is no shell, remote command, filesystem or device-control API exposed to the LAN.
- Flask's embedded server is intended for this private local prototype, not production or hostile networks.
- Stop with Ctrl+C. All pairing state and screen selections are discarded. No personal data is persisted by the app. Standard HTTP request logs appear in the terminal.
- If 8080/8081 are in use, choose different ports. If the terminal closes immediately, launch from Command Prompt to inspect the error.

## Tests

Run `python -m unittest -v` with Flask installed. Tests use Flask's test client and a fake ADB backend; physical Android/Windows and USB drivers require a real-device test.
