# Cost estimate, one day

Prepared 2026-12-25 from the Cloudflare Containers pricing page and the Workers Paid plan page as read that day. Figures marked (unverified) were not found on a current page.

Assumed day: one run of `run.sh` with the default waits, container awake about 4 hours in total (boot, 330 s stream, three 600 s sleep waits with a 5 minute `sleepAfter`, internet-off check), about 10 percent of the half vCPU actively busy.

| Item | Basis | Amount |
|---|---|---|
| Workers Paid plan | 5 USD per month; whether a partial month is prorated is (unverified), assume the full 5 USD if the account is not already on it | 0 to 5.00 |
| Container memory | `standard-1` is 4 GiB: 4 x 14,400 s = 57,600 GiB-s at 0.0000025 = 0.144 USD, inside the 25 GiB-hour monthly allowance (16 GiB-h used) | 0.00 to 0.14 |
| Container disk | 8 GB x 14,400 s = 115,200 GB-s at 0.00000007 = 0.008 USD, inside the 200 GB-hour allowance | 0.00 to 0.01 |
| Container CPU | 0.5 vCPU x 10 percent x 14,400 s = 720 vCPU-s at 0.00002 = 0.014 USD, inside the 375 vCPU-minute allowance | 0.00 to 0.01 |
| Container egress | a few MB, far under the 1 TB allowance for North America and Europe | 0.00 |
| Worker and Durable Object requests | a few hundred requests, far under the included monthly counts | 0.00 |
| Cloudflare Access | free for up to 50 users; one outside email, plus one optional second | 0.00 |
| One-time PIN identity provider | no charge (unverified) | 0.00 |
| Neon | Free plan covers one small PostgreSQL 18 project with scale to zero (plan limits unverified); on a paid usage plan, a day at the smallest compute is a few cents (rate unverified) | 0.00 to 0.10 |

Total for the day: about 0.00 to 0.26 USD when the account already has Workers Paid, up to about 5.30 USD if the plan is bought for the test.

Left running after the test: the container sleeps after `sleepAfter`, so idle cost is near zero, but the Workers Paid fee and any Neon paid plan continue until cancelled. Run `teardown.sh --yes` when done.
