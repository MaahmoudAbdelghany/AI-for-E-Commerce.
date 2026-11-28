# Operator Handover Runbook — AI for E-Commerce

This runbook provides concise, repeatable procedures for verifying the containerized stack locally, provisioning `AWS Secrets Manager` and GitHub OIDC credentials, deploying either AWS production topology, aligning reverse-proxy trust, rolling back releases, monitoring LLM/infrastructure costs, and running on-premise without AWS lock-in (`INV-01`, `INV-02`, `INV-04`, `INV-08`).

---

## 1. Local Docker Compose Verification

Run from the repository root on any host with Docker Engine and Compose v2 (zero external API keys required; defaults to offline `auto` demo mode with PostgreSQL 16 and Redis 7):

```bash
# 1. Validate compose syntax
docker compose config --quiet

# 2. Build hardened non-root images and launch all 4 services
docker compose up --build -d

# 3. Confirm all containers report healthy
docker compose ps

# 4. Verify backend health (expect cache_backend="redis" and session_backend="postgresql")
curl -fsS http://localhost:8000/health

# 5. Verify frontend local liveness and end-to-end backend readiness proxy
curl -fsS http://localhost:3000/ > /dev/null
curl -fsS http://localhost:3000/api/health

# 6. Open http://localhost:3000 in a browser and send a test Arabic or English query

# 7. Clean teardown including temporary local volumes
docker compose down -v
```

To test live external providers locally, create git-ignored `.env` overrides without committing secrets.

---

## 2. AWS Secrets Manager Setup (Secret Names Only)

Never commit real credentials, connection passwords, or provider tokens to Git, Docker layers, or CloudFormation templates (`INV-01`). Provision each secret directly in `AWS Secrets Manager` in the target region (`eu-central-1` for Topology A or `me-central-1` for Topology B) and pass only the resulting Secret ARNs into CloudFormation parameters:

| Secret Name | Runtime Env Variable | Description |
|:---|:---|:---|
| `commerce-ai/production/database-url` | `DATABASE_URL` | Async PostgreSQL connection string (`postgresql+asyncpg://...`) |
| `commerce-ai/production/redis-url` | `REDIS_URL` | Redis TLS/private connection string for cache and distributed rate limiter |
| `commerce-ai/production/serper-api-key` | `SERPER_API_KEY` | Commercial Shopping/Search API token |
| `commerce-ai/production/gemini-api-key` | `GEMINI_API_KEY` | Primary routed LLM provider key |
| `commerce-ai/production/groq-api-key` | `GROQ_API_KEY` | Secondary fallback LLM provider key |
| `commerce-ai/production/langfuse-public-key` | `LANGFUSE_PUBLIC_KEY` | Langfuse observability public identifier |
| `commerce-ai/production/langfuse-secret-key` | `LANGFUSE_SECRET_KEY` | Langfuse observability secret token |

Load secret payloads from a mode-`0600` local file so credentials never leak into shell history or process argv, then securely remove the temporary file immediately afterward:

```bash
# Write secret payload into a restricted temporary file outside the repo, then load via file://
umask 077
aws secretsmanager create-secret \
  --region <REGION> \
  --name commerce-ai/production/database-url \
  --secret-string file:///tmp/database-url.secret
rm -f /tmp/database-url.secret
```

All IAM execution and instance roles in `infra/aws/**` scope `secretsmanager:GetSecretValue` strictly to these explicit Secret ARNs (never wildcard `*`), and frontend execution/instance roles receive zero Secrets Manager permissions.

---

## 3. GitHub Actions OIDC IAM Role Setup for ECR Push

The repository CI workflow (`.github/workflows/ci.yml`) runs completely offline with `permissions: contents: read`, zero cloud credentials, and all third-party actions pinned to immutable 40-character commit SHAs. When enabling automated ECR image pushes from a dedicated release workflow, authenticate via **GitHub OIDC** instead of static IAM user access keys:

1. Create the GitHub OIDC identity provider in IAM (`https://token.actions.githubusercontent.com`, audience `sts.amazonaws.com`).
2. Create an IAM role (`commerce-ai-github-ecr-push`) with an exact `StringEquals` trust policy restricted to your repository and protected branch:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Federated": "arn:aws:iam::<ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com"
      },
      "Action": "sts:AssumeRoleWithWebIdentity",
      "Condition": {
        "StringEquals": {
          "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
          "token.actions.githubusercontent.com:sub": "repo:<GITHUB_ORG>/<GITHUB_REPO>:ref:refs/heads/main"
        }
      }
    }
  ]
}
```

3. Attach a least-privilege ECR push policy granting `ecr:GetAuthorizationToken` plus repository-scoped `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, and `ecr:PutImage` on the backend and frontend ECR repository ARNs only.
4. Push images tagged with the immutable git commit SHA (`${{ github.sha }}`) using SHA-pinned actions with workflow permissions `id-token: write` and `contents: read`:

```yaml
permissions:
  id-token: write
  contents: read

steps:
  - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
  - uses: aws-actions/configure-aws-credentials@ececac1a45f3b08a01d2dd070d28d111c5fe6722 # v4.1.0
    with:
      role-to-assume: arn:aws:iam::<ACCOUNT_ID>:role/commerce-ai-github-ecr-push
      aws-region: <REGION>
```

---

## 4. Deploying AWS Topologies

Choose the topology matching your region, cost profile, and compliance requirements. Always push immutable git-SHA (or digest) images to ECR prior to stack deployment (never deploy mutable tags):

| Dimension | Topology A — App Runner (`eu-central-1`) | Topology B — ECS Fargate + ALB + WAFv2 (`me-central-1`) |
|:---|:---|:---|
| Primary Goal | Lowest-cost MVP serverless containers (`MaxSize: 5` cap) | Enterprise MENA low-latency VPC + edge WAF protection |
| Template | `infra/aws/app-runner/cloudformation-apprunner.yaml` | `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml` |
| Service Descriptors | `apprunner-backend.yaml`, `apprunner-frontend.yaml` | `task-definition-backend.json`, `task-definition-frontend.json` |
| Private Backend Routing | `VPCEndpoint` (`apprunner.requests`) + `VpcIngressConnection` | Private Internal ALB + private Security Groups (zero `0.0.0.0/0` ingress) |
| Edge Protection | App Runner managed TLS + Redis `60 RPM` | `AWS WAFv2` (`300 req / 5 min` on `/api/v1/` with `URL_DECODE` + `NORMALIZE_PATH` + `LOWERCASE` + Managed Rules) + Redis `60 RPM` |
| Container Hardening | Non-root images + scoped IAM + VPC DNS egress (UDP/TCP 53) | Non-root `10001:10001`, `ReadonlyRootFilesystem: true`, `Drop: ["ALL"]`, split `FrontendTaskExecutionRole` |

### Topology A — AWS App Runner (`eu-central-1`)

```bash
# 1. Validate CloudFormation template
aws cloudformation validate-template \
  --region eu-central-1 \
  --template-body file://infra/aws/app-runner/cloudformation-apprunner.yaml

# 2. Deploy stack (supply real VPC, private subnets, CIDR, pre-pushed immutable image URIs, and Secret ARNs)
aws cloudformation deploy \
  --region eu-central-1 \
  --stack-name commerce-ai-production-apprunner \
  --template-file infra/aws/app-runner/cloudformation-apprunner.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    VpcId=<VPC_ID> \
    PrivateSubnetIds=<SUBNET_1>,<SUBNET_2> \
    VpcCidrBlock=<VPC_CIDR> \
    BackendImageUri=<ACCOUNT_ID>.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-production-backend:<GIT_SHA> \
    FrontendImageUri=<ACCOUNT_ID>.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-production-frontend:<GIT_SHA> \
    CorsAllowedOrigins=https://<YOUR_DOMAIN> \
    DatabaseUrlSecretArn=<DB_SECRET_ARN> \
    RedisUrlSecretArn=<REDIS_SECRET_ARN> \
    SerperApiKeySecretArn=<SERPER_SECRET_ARN> \
    GeminiApiKeySecretArn=<GEMINI_SECRET_ARN> \
    GroqApiKeySecretArn=<GROQ_SECRET_ARN> \
    LangfusePublicKeySecretArn=<LANGFUSE_PUB_ARN> \
    LangfuseSecretKeySecretArn=<LANGFUSE_SEC_ARN>
```

### Topology B — AWS ECS Fargate + ALB + AWS WAFv2 (`me-central-1`)

```bash
# 1. Validate CloudFormation template
aws cloudformation validate-template \
  --region me-central-1 \
  --template-body file://infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml

# 2. Deploy stack with private backend/DB/Redis security groups and Regional WAFv2 WebACL
aws cloudformation deploy \
  --region me-central-1 \
  --stack-name commerce-ai-production-ecs \
  --template-file infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    VpcId=<VPC_ID> \
    VpcCidrBlock=<VPC_CIDR> \
    PublicSubnetIds=<PUB_SUBNET_1>,<PUB_SUBNET_2> \
    PrivateSubnetIds=<PRIV_SUBNET_1>,<PRIV_SUBNET_2> \
    CertificateArn=<ACM_CERT_ARN> \
    BackendImageUri=<ACCOUNT_ID>.dkr.ecr.me-central-1.amazonaws.com/commerce-ai-production-backend:<GIT_SHA> \
    FrontendImageUri=<ACCOUNT_ID>.dkr.ecr.me-central-1.amazonaws.com/commerce-ai-production-frontend:<GIT_SHA> \
    CorsAllowedOrigins=https://<YOUR_DOMAIN> \
    DatabaseUrlSecretArn=<DB_SECRET_ARN> \
    RedisUrlSecretArn=<REDIS_SECRET_ARN> \
    SerperApiKeySecretArn=<SERPER_SECRET_ARN> \
    GeminiApiKeySecretArn=<GEMINI_SECRET_ARN> \
    GroqApiKeySecretArn=<GROQ_SECRET_ARN> \
    LangfusePublicKeySecretArn=<LANGFUSE_PUB_ARN> \
    LangfuseSecretKeySecretArn=<LANGFUSE_SEC_ARN>
```

Standalone task-definition updates (when iterating outside CloudFormation) can register `infra/aws/ecs-fargate/task-definition-backend.json` and `infra/aws/ecs-fargate/task-definition-frontend.json` via `aws ecs register-task-definition --region me-central-1 --cli-input-json file://...`.

---

## 5. Health Probes & Proxy Trust Alignment (`TRUSTED_PROXY_CIDRS` & `TRUST_PROXY_HEADERS`)

### Liveness vs Readiness Probes (`INV-08`)

- **Container & Load Balancer Liveness (`/` on Frontend, `/health` on Backend)**: App Runner, ECS Target Groups, and container health checks probe `/` on Next.js so a transient backend restart never triggers cascading frontend task evictions.
- **End-to-End Readiness (`/api/health` on Frontend)**: Operators and smoke scripts call `https://<PUBLIC_URL>/api/health` after rollout to verify end-to-end `Frontend -> Backend -> Redis/PostgreSQL` connectivity.

### Proxy Trust Alignment

Accurate per-client rate limiting requires both containers to agree on proxy header trust:

- **Local Development / Docker Compose**:
  - Frontend: `TRUST_PROXY_HEADERS=false` (never trusts unverified client-supplied `X-Forwarded-For`).
  - Backend: `TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128` (`uvicorn` runs with `--no-proxy-headers` so FastAPI middleware validates `X-Forwarded-For` explicitly against `TRUSTED_PROXY_CIDRS`).
- **Topology A — AWS App Runner (`eu-central-1`)**:
  - Frontend: `TRUST_PROXY_HEADERS=true`, routing via private `VpcIngressConnection` (`BACKEND_API_URL=https://<BACKEND_VPC_INGRESS_DOMAIN>`).
  - Backend: `TRUSTED_PROXY_CIDRS=<VPC_CIDR>,127.0.0.1/32,::1/128` — includes both the VPC CIDR and local loopback hops so App Runner's managed Envoy ingress proxy hop is trusted when walking `X-Forwarded-For` right-to-left.
- **Topology B — AWS ECS Fargate + ALB (`me-central-1`)**:
  - Frontend: `TRUST_PROXY_HEADERS=true` so the Next.js server-side `/api/v1/*` proxy forwards the ALB-validated `X-Forwarded-For` client IP.
  - Backend: `TRUSTED_PROXY_CIDRS=<VPC_CIDR>` (e.g., `10.0.0.0/16`) matching the VPC CIDR of the ALB and frontend containers so `extract_client_ip` extracts the true shopper IP rather than collapsing all traffic onto one proxy IP.

**Verification**: After deployment, inspect backend CloudWatch JSON logs for `rate_limiter_initialized` (`backend: "redis"`) and confirm distinct client IPs receive independent `RATE_LIMIT_RPM` buckets while repeated bursts from a single client return HTTP `429` with `Retry-After` and `X-Request-ID`.

---

## 6. Rollback Procedures

Because ECR repositories enforce `IMMUTABLE` image tags, every deployed commit SHA remains immediately re-deployable:

- **Topology A (App Runner)**:
  - Re-run `aws cloudformation deploy` with `BackendImageUri=...:<PREVIOUS_GOOD_SHA>` and/or `FrontendImageUri=...:<PREVIOUS_GOOD_SHA>`, or call `aws apprunner update-service` referencing the prior ECR digest.
- **Topology B (ECS Fargate)**:
  - Roll back immediately to the previous task definition revision:
    ```bash
    aws ecs update-service \
      --region me-central-1 \
      --cluster commerce-ai-production-cluster \
      --service commerce-ai-production-backend \
      --task-definition commerce-ai-production-backend:<PREVIOUS_REVISION> \
      --force-new-deployment
    ```
  - For infrastructure-level stack regressions, execute `aws cloudformation rollback-stack --region <REGION> --stack-name <STACK_NAME>`.

---

## 7. Cost Monitoring & Guardrails (Langfuse + CloudWatch)

- **LLM Unit Economics (Langfuse)**:
  - Monitor per-trace LLM call counts (`<= 2` calls/turn per `INV-04`), prompt/completion token distributions, and average uncached turn cost (`<= $0.002`).
  - Alert if cache hit ratio drops sharply or if fallback model latency rises.
- **Infrastructure & Abuse Monitoring (CloudWatch + AWS Budgets)**:
  - App Runner `AutoScalingConfiguration` caps horizontal scale at `MaxSize: 5` (`MinSize: 1`, `MaxConcurrency: 100`) to prevent runaway compute billing during traffic spikes.
  - Create AWS Budgets alerts at 50%, 80%, and 100% of monthly spend.
  - Monitor `AWS WAFv2` CloudWatch metrics (`ApiV1RateLimit300Per5Min`, `AWSManagedRulesCommonRuleSet`, `AWSManagedRulesKnownBadInputsRuleSet`) for blocked request spikes.
  - Query `/ecs/commerce-ai-production-backend` via CloudWatch Logs Insights for `rate_limiter_initialized`, HTTP `429` counts, and any Redis circuit-breaker fallback warnings (`INV-08`).

---

## 8. On-Premise & Private Cloud Portability

Per `INV-02`, zero domain, ranking, or agent modules import proprietary AWS SDKs. The exact same Docker images built from `infra/docker/backend.Dockerfile` and `infra/docker/frontend.Dockerfile` run unmodified on enterprise on-premise infrastructure:

- **Orchestrators**: Deploy to `kubeadm`, `Rancher`, `OpenShift`, or single-host Docker Compose/Podman using the same environment variables (`DATABASE_URL`, `REDIS_URL`, `BACKEND_API_URL`, `TRUSTED_PROXY_CIDRS`, `TRUST_PROXY_HEADERS`).
- **Private Data & Local LLMs**: Point `DATABASE_URL` and `REDIS_URL` to internal enterprise clusters and configure `LLM_PRIMARY_MODEL` against an internal OpenAI-compatible inference server (`vLLM` or `Ollama`) without changing application code.
