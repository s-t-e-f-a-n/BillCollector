# Prerequisites

BillCollector requires the following services:

- Docker environment
- Vaultwarden (docker image: vaultwarden/server:latest) with Bitwarden API (<https://bitwarden.com/help/vault-management-api/>) in one docker stack
- Secure HTTPS access for account management and usage of Vaultwarden with:
  - nginxproxymanager with Let's Encrypt (docker image: jc21/nginx-proxy-manager:latest)
  - Duckdns account & config -> redirect to local IP address

Duck DNS, the reverse proxy, and public DNS are optional: the [quick
start](QUICKSTART.md) works on a local network with just the vault's
`bw serve` API. Set them up if you want account management (and Vaultwarden
itself) reachable by name with a trusted certificate.

## Docker Environment

It is assumed that you have a docker environment up and running. There are different options you can choose from: Docker Desktop on a Linux or Windows machine or for your Mac, docker on the command line, etc.

I have it running on my self-built Mini-ITX Intel Pentium J5040 NAS hardware equipped with the Debian Linux based NAS operating system [openmediavault](https://www.openmediavault.org/) (OMV).

## Vault of Secrets

BillCollector uses the self-hosted [Vaultwarden](https://github.com/dani-garcia/vaultwarden) password manager.

Why Vaultwarden?

1. It is a resource-light-weight alternative to Bitwarden.
2. It is compatible with the Bitwarden Vault Management API integrated in the [Bitwarden CLI](https://github.com/bitwarden/cli) which BillCollector uses for login data retrieval.
3. It stores your login data safely.
4. It is feature-rich, including the management of Time-Based One-Time (TOTP) passwords.

> 💡 **Tip**
> On [Vaultwarden Docker](https://github.com/s-t-e-f-a-n/Vaultwarden), you'll get the Vaultwarden and the Bitwarden CLI as a `Dockerfile` and a `docker-compose.yml`. Follow the installation guide over there.

## Enabling DNS and HTTPS with Let's Encrypt certs

> 💡 **Tip**
> This configuration will not only support your BillCollector setup but also improves the user experience when accessing all your other locally running dockerized web services:

Vaultwarden only allows secure HTTPS access by default. Suppose you want to run an instance of Vaultwarden that can only be accessed from your local network by name instead of IP address and you want to use Let's Encrypt certificates.

Currently, the simplest option is offered by [Duck DNS](https://www.duckdns.org) as a free Domain Name Service (DNS) in combination with the locally dockerized [Nginx Proxy Manager](https://nginxproxymanager.com).

The cool thing about DuckDNS is not only that it is free of charge but also that it allows wildcard domains and local IP address names. For the latter, however, DNS rebind protection must also be configured in your router.

The only downside of Duck DNS is that you cannot freely choose your domain name because it will follow the naming scheme [https://\<your subdomain\>.duckdns.org](https://www.duckdns.org).

Steps to follow:

1. If you don't already have an account, create one at <https://www.duckdns.org/>. Define a subdomain name either used as a wildcard domain (e.g., my-domain.duckdns.org) or just a single domain name.

2. Configure the DNS Rebind Protection in your router: For Fritz!Box routers go to `/Heimnetz/Netzwerk/Netzwerkeinstellungen/DNS-Rebind-Schutz` and enter the hostname you configured in Duck DNS.

3. Check the setup of your domain name was successful.
   On your Windows machine `<WIN>R cmd` and enter `nslookup <your subdomain>.duckdns.org`. The response should list the name server and the IP address your subdomain resolves to.

   Alternatively, on your Linux machine use a tool like `dig` to check Duck DNS is resolving your domain name.

4. Now we are ready to install NPM from the guide at the [Nginx Proxy Manager](https://nginxproxymanager.com).

    a. After you've run your NPM container the first time, enter the web UI using the default credentials and change them to your private ones.

    b. Go to `SSL Certificates`, Press `Add SSL Certificate` and choose `Let's Encrypt`.
       - In the form fill in the field `Domain Names` either with wildcard like `*.my-domain.duckdns.org` and `my-domain.duckdns.org` or just a single domain like `my-vw.duckdns.org`.
       - In the same form fill in the field `Email address for Let's Encrypt` you want Let's Encrypt to link the certificates in their database with.
       - Enable the switch `Use DNS Challenge`, choose `DuckDNS` from the list and enter the token from step 1 into the text box by replacing `your-duckdns-token` in `dns_duckdns_token=your-duckdns-token`.
       - You may leave `Propagation Seconds` blank or fill in a number of seconds to wait for DNS propagation before it fails.
       - Enable the switch `I agree...` and press `Save`.
       - Now it may take some seconds to finalize the Let's Encrypt DNS Challenge.
       - When finished successfully, a new SSL certificate is configured with an expiry in some months which will be updated automatically by your NPM.

    c. Go to `Hosts`, choose `Proxy Hosts`, and Press `Add Proxy Host`.
       - In the form of tab `Details` fill in the domain name you want to access Vaultwarden locally, like `vault.my-domain.duckdns.org` (using your wildcard domain) or `my-vw.duckdns.org`.
       - In the same form fill `Scheme` with `http`, `Forward Hostname/IP` with the IP address of your Vaultwarden Host (i.e., the IP of your Host running the docker in your local environment), and `Forward Port` with the port Vaultwarden is listening on (typically 80 for HTTP).
       - In the form of tab `SSL` enter the SSL certificate name(s) configured in step b. and enable the switches `Force SSL` and `HTTP/2 Support`.
       - Press `Save`.

    d. Test the accessibility of your Vaultwarden Web UI in your browser by entering [https://vault.my-domain.duckdns.org](https://vault.my-domain.duckdns.org) or [https://my-vw.duckdns.org](https://my-vw.duckdns.org).
