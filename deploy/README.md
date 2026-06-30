# deploy/

Out-of-cluster deployment artifacts. The main app runs on Kubernetes (see [`helm/`](../helm/)); this
folder holds the pieces that can't.

- [`livekit/`](./livekit/) — the **telephony media edge** (`livekit-server` + `livekit-sip`) on a public-IP
  VM. Timeweb's managed K8s LoadBalancer can't do UDP, so SIP/RTP terminates on a VM attached to the
  cluster's VPC while the rest of the telephony stack stays in k8s. See [`livekit/README.md`](./livekit/README.md).
- [`placeholder/`](./placeholder/) — static "Скоро" brand-protection pages for owned-but-unlaunched domains
  (e.g. `alloya.kz`), served by Caddy on a tiny VPS. See [`placeholder/README.md`](./placeholder/README.md).
