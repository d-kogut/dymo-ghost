# dymo-ghost

**Drukarka-duch DYMO LabelWriter Wireless.** Telefon widzi bezprzewodową drukarkę etykiet,
której nie ma, a drukuje Twój stary **LabelWriter 450** na USB.

Oficjalna aplikacja mobilna **DYMO Connect** drukuje tylko na drukarkach sieciowych, takich jak
LabelWriter Wireless. dymo-ghost działa obok LabelWritera 450 podłączonego przez USB
(Raspberry Pi, dowolny Linux, Docker, LXC na Proxmoxie albo Mac z OrbStackiem). Ogłasza się w
sieci jako LabelWriter Wireless, mówi jego protokołem na porcie TCP 9100 i przekazuje każdą
etykietę do LW450.

Projekt opiera się na analizie protokołu z [minlux/dymon](https://github.com/minlux/dymon).

> Projekt nie jest powiązany z DYMO. DYMO® i LabelWriter® są znakami towarowymi Sanford, L.P.
> Szczegóły w [NOTICE.md](NOTICE.md).

## Stan

| | |
|---|---|
| DYMO Connect na **iOS** | ✅ znajduje drukarkę i drukuje: etykiety tekstowe (54×101 mm) i z kodem kreskowym w trybie grafiki (28×89 mm) |
| Prawdziwy LabelWriter 450 | ✅ przez libusb: macOS + OrbStack oraz NAS QNAP ze stosem w Portainerze (`compose.yaml`) |
| Linux `usblp` (`/dev/usb/lp0`) | ✅ testowany na symulowanym LW450; ten sam strumień komend co ścieżka libusb |
| Protokół LW Wireless | ✅ sprawdzony na prawdziwym ruchu: DYMO Label (desktop) ↔ prawdziwy LabelWriter Wireless (z nagrań dymon) oraz DYMO Connect iOS ↔ dymo-ghost |
| DYMO Connect na Androida | ❓ jeszcze nie testowany |

## Uruchomienie

### Raspberry Pi / Linux

```bash
lsusb | grep 0922        # 0922:0020 = LabelWriter 450 (0021 Turbo, 0022 Twin Turbo)
ls -l /dev/usb/lp0       # wymaga modułu usblp: sudo modprobe usblp

git clone --recurse-submodules https://github.com/d-kogut/dymo-ghost.git /opt/dymo-ghost
cd /opt/dymo-ghost
python3 -m venv .venv && .venv/bin/pip install .
sudo useradd --system --no-create-home --groups lp dymoghost

sudo -u dymoghost .venv/bin/dymo-ghost --device /dev/usb/lp0 -v     # test na pierwszym planie
sudo cp contrib/dymo-ghost.service /etc/systemd/system/ && sudo systemctl enable --now dymo-ghost
```

Jeśli LW450 jest skonfigurowany w CUPS, usuń go stamtąd: backend USB CUPS-a zabiera urządzenie
sterownikowi `usblp`. Opcjonalna reguła `contrib/99-dymo-lw450.rules` daje drukarce stałą
nazwę `/dev/dymo450`.

### Docker Compose (Linux)

Gotowe obrazy dla amd64, arm64 i arm/v7 (32-bitowy Raspberry Pi OS) są publikowane w
`ghcr.io/d-kogut/dymo-ghost`. Wystarczy sam plik [`compose.yaml`](compose.yaml):

```bash
curl -O https://raw.githubusercontent.com/d-kogut/dymo-ghost/main/compose.yaml
docker compose up -d && docker compose logs -f
```

`network_mode: host` jest wymagany, bo multicast mDNS nie przechodzi przez NAT Dockera. Ustaw
w `DYMOGHOST_SERIAL` dowolne stałe 6 znaków hex, żeby telefony rozpoznawały drukarkę po
restartach.

Kontener znajduje drukarkę po identyfikatorze USB przez libusb, więc nie ma znaczenia, do
którego portu USB jest wpięta, a przepięcie jej przy działającym kontenerze też jest w porządku.
Dlatego kontener działa jako root, z dostępem do `/dev/bus/usb` hosta i do urządzeń USB
(`device_cgroup_rules`). Wariant przypięty do urządzenia `usblp` hosta jest opisany w komentarzu
na końcu `compose.yaml`. Budowanie obrazu z lokalnej kopii repo:
`docker compose -f compose.yaml -f compose.build.yaml up -d --build`.

### Portainer (QNAP, Synology, dowolny host z Dockerem)

Nic nie trzeba zmieniać: `compose.yaml` działa jako stos Portainera.

1. *Stacks → Add stack*, nazwa `dymo-ghost`.
2. Albo *Repository*: URL `https://github.com/d-kogut/dymo-ghost`, referencja `refs/heads/main`,
   ścieżka `compose.yaml`, albo *Web editor*: wklej [`compose.yaml`](compose.yaml).
3. *Environment variables*:

   | Zmienna | Przykład | |
   |---|---|---|
   | `DYMOGHOST_SERIAL` | `A1B2C3` | 6 znaków hex w nazwie `DYMOLWWxxxxxx`, ustaw na stałe |
   | `DYMOGHOST_ADVERTISE_IP` | `192.168.1.60` | adres hosta w LAN; zalecane na NAS-ach, które mają wiele interfejsów mostkowych |
   | `DYMOGHOST_DEVICE` | `usb:0922:0021` | tylko do wskazania konkretnego modelu; domyślne `usb` bierze pierwszy LW450 / 450 Turbo / 450 Twin Turbo |
   | `DYMOGHOST_DEBUG` | `1` | log każdej komendy |

4. *Deploy the stack* i sprawdź log kontenera.

Działa dowolny port USB. Sam NAS nie może udostępniać drukarki: wyłącz jego własne
udostępnianie drukarek USB, bo inaczej będzie walczył z dymo-ghost o urządzenie.

### macOS + OrbStack (drukarka na USB Maca)

Kernel OrbStacka nie ma `usblp`, więc dymo-ghost rozmawia z drukarką przez libusb. Multicast
nie wychodzi z maszyny wirtualnej OrbStacka, dlatego drukarkę ogłasza sam macOS.

```bash
orbctl usb list                       # znajdź "DYMO LabelWriter 450" (nie podpinaj karty sieciowej!)
orbctl usb attach <ID>                # tryb dedykowany: macOS nie widzi drukarki do detach
docker compose -f compose.orbstack.yaml up -d
nohup contrib/macos-advertise.sh > data/advertise.log 2>&1 &      # Bonjour przez dns-sd -P
docker logs -f dymo-ghost
```

### Proxmox LXC

Na hoście: `modprobe usblp` (i dopisz do `/etc/modules`). Potem przekaż urządzenie do kontenera:

```bash
pct set <ID> --dev0 /dev/usb/lp0,gid=7,mode=0660        # Proxmox VE 8.1+
```

W kontenerze instalacja jak na Raspberry Pi. Kontener musi być w tej samej sieci L2 / VLAN-ie
co telefony.

## Opcje

Pełna lista: `dymo-ghost --help`. Każda opcja ma też zmienną środowiskową `DYMOGHOST_*`.

| Opcja | |
|---|---|
| `--device /dev/usb/lp0` | LW450 przez usblp (domyślnie) |
| `--device usb` / `usb:0922:0020` | LW450 przez libusb (OrbStack albo brak usblp) |
| `--pbm-dir DIR` | zapisuj każdą etykietę jako PBM; bez `--device`: tryb na sucho, bez drukarki |
| `--serial A1B2C3` | 6 znaków hex w nazwie `DYMOLWWxxxxxx` (domyślnie z MAC hosta) |
| `--instance-name`, `--hostname`, `--txt KEY=VALUE` | zmiana ogłoszenia Bonjour bez zmian w kodzie |
| `--advertise-ip` | IPv4 w rekordzie A mDNS (domyślnie wykrywany) |
| `--no-mdns` | bez ogłaszania (np. robi to macOS albo avahi) |
| `--dump-raw DIR` | zapis surowych bajtów każdego połączenia TCP |
| `--status-timeout 1.0` | maks. czas jednego zapytania o status drukarki [s] |
| `-v` | log każdej komendy i odpowiedzi statusu |

## Drukowanie z DYMO Connect

1. Telefon musi być w tej samej sieci / VLAN-ie co dymo-ghost.
2. Na iOS włącz *Ustawienia → Prywatność i ochrona → Sieć lokalna → DYMO Connect*. Bez tego iOS
   po cichu blokuje Bonjour.
3. W aplikacji dodaj drukarkę — pojawi się **DYMO LabelWriter Wireless**. Wybierz typ etykiety
   włożonej do LW450 i drukuj.

Co widać w logu: mniej więcej co 30 s aplikacja odpytuje status (`ESC A 0`). Job drukowania
wygląda tak: `ESC A 1` → `ESC s job_id=…` → `ESC D … lines=… dots=…` → `ESC G` → `ESC A 0` →
`ESC E` → `ESC Q`.

## Rozwiązywanie problemów

**Aplikacja nie znajduje drukarki**
- Sprawdź ogłoszenie z innego komputera: `dns-sd -B _pdl-datastream._tcp` (macOS) albo
  `avahi-browse -rt _pdl-datastream._tcp` (Linux).
- Telefon i dymo-ghost muszą być w tym samym VLAN-ie. W przeciwnym razie włącz reflektor mDNS
  (np. *Multicast DNS* w UniFi) i przepuść TCP 9100.
- Multicast przez Wi-Fi bywa gubiony. Najpewniej działa host z dymo-ghost podłączony kablem.
- Zamknij całkiem aplikację i otwórz ją ponownie; potrafi zapamiętać drukarkę jako niedostępną.

**Działało, a potem drukarka zniknęła z aplikacji**
Szukaj w logu `LW450 did not answer ESC A` albo `LW450 status query failed`. Aplikacja
odrzuca drukarki, które wolno odpowiadają na zapytania o status. Zawieszony LW450 nie odpowiada
nawet na zapytania kontrolne USB. Wyłącz i włącz drukarkę (OrbStack podepnie ją ponownie), potem
zrestartuj dymo-ghost.

**Łączy się, ale nie drukuje**
Szukaj w logu `UNKNOWN`, `stray bytes` albo `ESC V / ESC U requested`. Zdekoduj zrzut:

```bash
python3 -m dymoghost.decode data/dumps/<plik>.bin --pbm-dir /tmp/decoded
```

## Podgląd ruchu sieciowego

- `-v` loguje każdą komendę i każdą odpowiedź statusu w hex.
- `--dump-raw DIR`, potem `python3 -m dymoghost.decode`.
- `sudo tcpdump -i eth0 -w lww.pcap 'tcp port 9100 or udp port 5353'`, potem Wireshark z
  filtrami `tcp.port == 9100` albo `mdns`.
- Zapis strumienia z Wiresharka: *Follow → TCP Stream* → kierunek telefon → drukarka → *Raw* →
  *Save as*, potem `python3 -m dymoghost.decode plik.bin`.
- Ruch samego iPhone'a: podłącz go kablem do Maca, `rvictl -s <UDID>`, nagrywaj `rvi0` w
  Wiresharku, na koniec `rvictl -x <UDID>`.

## Testy bez sprzętu

`dymon_pbm` z [dymon](https://github.com/minlux/dymon) mówi protokołem LabelWriter Wireless,
więc dobrze zastępuje telefon:

```bash
cmake -S third_party/dymon -B build/dymon && cmake --build build/dymon --target dymon_pbm
build/dymon/dymon_pbm --net <ip-dymo-ghost> third_party/dymon/doc/eagle_25x25.pbm
```

Testy automatyczne symulują LW450 na pseudo-terminalu (`tests/lw450_sim.py`):

```bash
python3 -m unittest discover -s tests -v
DYMON_PBM=build/dymon/dymon_pbm python3 -m unittest discover -s tests -v   # + test z dymon (wolny port 9100)
```

## Jak tłumaczony jest protokół

| LabelWriter Wireless (od aplikacji) | LabelWriter 450 (USB) |
|---|---|
| `ESC A m` → odpowiedź 32 B | `ESC A` → 1 bajt statusu (gotowość, papier, zacięcie) → 32-bajtowy status LWW |
| `ESC s <id joba>` | początek joba: `ESC Q 00 00`, `ESC B 0` (jak sterownik DYMO / dymon) |
| `ESC C <procent>` / `ESC e` | `ESC c/d/e/g` (75 / 87,5 / 100 / 112,5 %) |
| `ESC L <u16 LE>` | `ESC L <u16 BE>`; `0` (iOS: „zwykłe etykiety”) → domyślne 3058 dla 450, wysyłane zawsze |
| `ESC h` / `ESC i` | bez zmian (300×300 / 300×600 dpi) |
| `ESC M`, `ESC T`, `ESC n`, `ESC q`, `ESC o` | tylko stan i log |
| `ESC D bpp align linie kropki` + bitmapa | `ESC D <bajty na linię>` + jedna linia `SYN` na wiersz bitmapy |
| `ESC G` / `ESC E` | bez zmian |
| `ESC Q` | koniec joba, zwolnienie blokady drukarki |

Blokada działa jak w LWW/550: gdy jeden klient drukuje, `ESC A 1` od drugiego dostaje status 5
(„lock not granted”).

## Ograniczenia

- `ESC V` (wersja) dostaje odpowiedź w formacie LW550 z wersją firmware 0. DYMO Connect na macOS
  pyta o nią przed każdym wydrukiem (bez odpowiedzi czeka ~27 s), a przy wersji 0 jego sterownik
  nie włącza kompresji danych. `ESC U` (SKU z NFC, tylko LW550) nie dostaje odpowiedzi.
- Tylko 1 bpp, maks. 672 kropki szerokości (głowica 56 mm, jak w LWW).
- Brak strony WWW drukarki (port 80) i trybu punktu dostępowego.

## Licencja

MIT, zobacz [LICENSE](LICENSE). Informacje o zewnętrznym kodzie i znakach towarowych:
[NOTICE.md](NOTICE.md).
