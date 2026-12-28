# karaoke-net: fixed IPs + DNS for blue/green

kind can't assign static node IPs, so a dedicated docker network `karaoke-net`
(172.30.0.0/24) is created once and each node is attached with an explicit `--ip`.
That IP is a static IPAM entry and survives container restarts. NodePorts listen on
every node interface, so `172.30.0.11:30920` reaches OpenSearch from the host.

| Colour | Cluster / node | karaoke-net IP |
| --- | --- | --- |
| blue (legacy) | `karaoke` / `karaoke-control-plane` | 172.30.0.11 |
| green | `karaoke-green` / `karaoke-green-control-plane` | 172.30.0.12 |
| gateway | — | 172.30.0.1 |

## NodePorts (identical on both colours, pinned in the manifests/components)

| Service | NodePort | Reached as |
| --- | --- | --- |
| OpenSearch | 30920 | `os.active.karaoke.internal:30920` |
| karaoke-api | 30800 | `api.active.karaoke.internal:30800` |
| RabbitMQ AMQP | 30567 | `mq.active.karaoke.internal:30567` |
| RabbitMQ mgmt | 30156 | `mq.active.karaoke.internal:30156` |
| Dashboards | 30601 | `dash.active.karaoke.internal:30601` |

## DNS (dnsmasq, already the host resolver)

`/etc/dnsmasq.d/karaoke-bg.conf` adds one `addn-hosts` file (one-time, needs a
dnsmasq restart). The switch only rewrites `/etc/dnsmasq.karaoke-hosts` and sends
SIGHUP — dnsmasq re-reads addn-hosts on SIGHUP (it does NOT re-read `address=`
lines, which is why hostfile form is used). `.internal` is a reserved private TLD
(no mDNS clash, unlike `.local`).

Do NOT touch `/etc/dnsmasq.d/kind.conf` — other tooling rewrites it.

Setup / teardown commands live in scripts/kind_bg/net_setup.sh and switch.sh.
