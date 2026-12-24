FROM ghcr.io/niknakk/wisafe2-firmware:0.1.1
COPY nano.py /opt/wisafe2/app/nano.py
LABEL io.hass.name="WiSafe2 Nano Protocol 2" io.hass.version="1.1.2"
CMD ["/command/with-contenv", "python3", "-u", "/opt/wisafe2/app/nano.py"]
