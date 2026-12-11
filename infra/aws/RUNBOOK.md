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
| Primary Goal | Lowest-cost MVP serverless containers (closed-beta default `MinSize: 1` / `MaxSize: 5`, GA `2–10`, hard cap `10`) | Enterprise MENA low-latency VPC + edge WAF protection (closed-beta default `ServiceMinCapacity: 1` / `ServiceMaxCapacity: 5`, GA `2–10` Multi-AZ, hard cap `10`) |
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
  - App Runner `AutoScalingConfiguration` (`AutoScalingMinSize=1`, `AutoScalingMaxSize=5`, `AutoScalingMaxConcurrency=100` by default; `MaxValue: 10` hard ceiling) and ECS Fargate Application Auto Scaling (`ServiceMinCapacity=1`, `ServiceMaxCapacity=5`, `CpuTargetUtilization=60`, `AlbRequestsPerTarget=1200`; `MaxValue: 10` hard ceiling) prevent runaway compute billing during traffic spikes. Note that changing App Runner `AutoScalingConfiguration` parameters replaces the scaling configuration revision on deploy.
  - Create AWS Budgets alerts at 50%, 80%, and 100% of monthly spend.
  - Monitor `AWS WAFv2` CloudWatch metrics (`ApiV1RateLimit300Per5Min`, `AWSManagedRulesCommonRuleSet`, `AWSManagedRulesKnownBadInputsRuleSet`) for blocked request spikes.
  - Query `/ecs/commerce-ai-production-backend` via CloudWatch Logs Insights for `rate_limiter_initialized`, HTTP `429` counts, and any Redis circuit-breaker fallback warnings (`INV-08`).

---

## 8. On-Premise & Private Cloud Portability

Per `INV-02`, zero domain, ranking, or agent modules import proprietary AWS SDKs. The exact same Docker images built from `infra/docker/backend.Dockerfile` and `infra/docker/frontend.Dockerfile` run unmodified on enterprise on-premise infrastructure:

- **Orchestrators**: Deploy to `kubeadm`, `Rancher`, `OpenShift`, or single-host Docker Compose/Podman using the same environment variables (`DATABASE_URL`, `REDIS_URL`, `BACKEND_API_URL`, `TRUSTED_PROXY_CIDRS`, `TRUST_PROXY_HEADERS`).
- **Private Data & Local LLMs**: Point `DATABASE_URL` and `REDIS_URL` to internal enterprise clusters and configure `LLM_PRIMARY_MODEL` against an internal OpenAI-compatible inference server (`vLLM` or `Ollama`) without changing application code.

---

## 9. Observability Stack Deployment (CloudWatch Dashboards, Alarms & SNS)

Deploy the zero-IAM observability stack (`infra/aws/observability/cloudformation-observability.yaml`) in the same AWS region as your backend logs (`eu-central-1` for App Runner or `me-central-1` for ECS Fargate):

1. **Validate the template offline/pre-deploy**:
   ```bash
   aws cloudformation validate-template \
     --template-body file://infra/aws/observability/cloudformation-observability.yaml
   ```
2. **Deploy against the backend CloudWatch Log Group**:
   ```bash
   aws cloudformation deploy \
     --region me-central-1 \
     --stack-name commerce-ai-prod-observability \
     --template-file infra/aws/observability/cloudformation-observability.yaml \
     --parameter-overrides \
       ProjectName=commerce-ai \
       Environment=prod \
       BackendLogGroupName=/ecs/commerce-ai-prod-backend \
       MetricNamespace=CommerceAI/Production \
       DailySpendCapUsd=5.0 \
       MinTurnsForRatioAlarms=20 \
       AlarmEmail=ops@example.com
   ```
   Confirm the SNS email subscription link on `AlertTopic` delivered to `AlarmEmail` (or leave `AlarmEmail=""` and subscribe Slack/PagerDuty HTTPS endpoints post-deploy).
3. **10 Dashboard Widgets (`OperationsDashboard`)**: Requests/min, P50/P95 Latency, Cache Hit Rate %, Intent Tier Mix (`tier0`/`tier1`/`tier2`), LLM Primary vs Fallback Rate %, Daily Spend % of Cap, Degraded Response Rate %, Off-topic & Refusal Counts, Circuit Breaker Open Events, and Thumbs Up vs Down Feedback.
4. **7 Configured Alarms (`TreatMissingData: notBreaching`)**:
   - `LatencyP95HighAlarm`: P95 turn latency > 3000 ms for 2 consecutive 5-minute windows (`Period: 300`, `EvaluationPeriods: 2`).
   - `DegradedRateHighAlarm`: Degraded turn rate > 5% over 15 minutes (`Period: 900`, volume-guarded by `MinTurnsForRatioAlarms`).
   - `CacheHitRatioLowAlarm`: L1+L2 catalog cache hit ratio < 40% over 1 hour (`Period: 3600`, volume-guarded by `MinTurnsForRatioAlarms`).
   - `DailySpendHighAlarm`: Daily USD spend > 80% of `DailySpendCapUsd` over 24 hours (`Period: 86400`).
   - `CircuitBreakerOpenAlarm`: Any circuit breaker transitions to `OPEN` (`>= 1` within `Period: 60`).
   - `RollbackTriggerLatencyAlarm`: Rollback trigger when P95 latency > 4000 ms within 5 minutes.
   - `RollbackTriggerDegradedAlarm`: Rollback trigger when degraded rate > 10% within 5 minutes.

---

## 10. Gradual Rollout & Post-Deploy Rollback Criteria

- **Gradual Rollout**:
  - Ship backend/frontend container digests tagged by immutable commit SHA first to `staging`, confirm health (`/api/health`), SSE streaming, and dashboard green baselines, then promote the identical image digest to `prod` and monitor the first **30 minutes** closely on `OperationsDashboard`.
- **Automatic Operator Rollback Trigger (within 30 minutes of deploy)**:
  - Roll back **immediately** if either rollback alarm fires (`RollbackTriggerLatencyAlarm`: **P95 > 4s** OR `RollbackTriggerDegradedAlarm`: **degraded rate > 10%**) within 30 minutes of deployment:
    - **App Runner (`eu-central-1`)**: re-deploy the previous immutable commit SHA tag via `aws apprunner update-service` or `aws cloudformation deploy`.
    - **ECS Fargate (`me-central-1`)**: run `aws ecs update-service ... --task-definition commerce-ai-prod-backend:<PREVIOUS_REVISION> --force-new-deployment`.

---

## 11. Weekly Live Eval Gate (`.github/workflows/live-evals.yml`)

- Runs automatically every **Monday (`06:00 UTC`)** or manually via GitHub Actions **`workflow_dispatch`** (optional inputs `max_cases <= 20` and `max_cost_usd`).
- Exercises up to 20 curated golden scenarios in two sequential live LLM passes (**Gemini primary-only**, then **Groq primary-only**) against real **Serper** search results (`CATALOG_MODE=serper`, `LLM_MODE=live`) under a hard cumulative spend cap.
- Required GitHub Actions repository secrets: `GEMINI_API_KEY`, `GROQ_API_KEY`, `SERPER_API_KEY` (if all required secrets are absent, the workflow exits green with a `::notice::` annotation without hitting external APIs).
- Every weekly run uploads JSON + Markdown eval artifacts stamped with `PROMPT_VERSION`, `SCORING_VERSION`, `catalog_version`, per-provider pass rates (`>= 90%`), `hallucination_rate == 0`, `anti_accessory_compliance_rate == 100%`, `safety_compliance_rate == 100%`, and `max_llm_calls_per_turn <= 2` (`$GITHUB_STEP_SUMMARY`).

---

## 12. Weekly Thumbs-Down Review Loop (Langfuse + CloudWatch Logs Insights)

Every Monday alongside live evals, review negative shopper feedback from the prior 7 days and promote validated edge cases into `backend/tests/evals/golden_dataset.json`:

1. **Query Langfuse**: filter traces where `score.name = "user_feedback"` and `value = 0` (`rating = "down"`) to inspect prompt version, scoring version, intent classification, retrieved offers, and model latency/fallback state (never store raw unhashed session tokens).
2. **Correlate via CloudWatch Logs Insights** on `BackendLogGroupName`:
   ```sql
   fields @timestamp, request_id, session_hash, rating
   | filter event = "feedback_recorded" and rating = "down"
   | sort @timestamp desc
   | limit 100
   ```
   Then join `request_id` against `event = "chat_turn_completed"` to inspect `tier`, `llm_provider`, `cache_layer`, `degraded_reason`, and `scope`.
3. **Curate New Golden Cases**: anonymize the shopping pattern, add a deterministic test scenario to `backend/tests/evals/golden_dataset.json`, and verify CI golden evals stay green before merging.

---

## 13. Sale-Day Playbook

Follow this timed checklist before, during, and after major promotional events (e.g., White Friday / Ramadan / 11.11 spikes targeting up to `120 req/s`):

### T-7 Days — Provider Quotas & Spend Cap
- **Gemini & Serper Quota Pre-Booking**: Request temporary RPM/TPM and QPS ceiling increases with Google Gemini and Serper.dev matching projected sale-day `120 req/s` × cache-miss share.
- **Groq Fallback Capacity Check**: Verify `GROQ_API_KEY` tier RPM/TPM limits can absorb Tier-1 fallback traffic if Gemini rate-limits or opens its per-container circuit breaker.
- **Daily Spend Cap Review**: Review `DAILY_SPEND_CAP_USD` (default `$5.00`) against expected cold-miss Serper/LLM volume for the sale window so legitimate traffic does not trip `spend_cap` prematurely.

### T-1 Day — GA Capacity Profile & Load Test
- **Switch to GA Capacity Profile** (99.9% Multi-AZ target; closed-beta default remains `1..5` for 99.5%):
  - **Topology A (App Runner, `eu-central-1`)** — pass explicit `--parameter-overrides`:
    ```text
    AutoScalingMinSize=2 AutoScalingMaxSize=10 AutoScalingMaxConcurrency=80
    ```
  - **Topology B (ECS Fargate, `me-central-1`)** — ensure `PrivateSubnetIds` span `>= 2` Availability Zones and pass explicit `--parameter-overrides`:
    ```text
    ServiceMinCapacity=2 ServiceMaxCapacity=10 CpuTargetUtilization=60 AlbRequestsPerTarget=1200
    ```
- **Run Local Mock-Provider Load Test** on adequate load-generation hardware and record P95 / error rate:
  ```bash
  # Terminal 1: backend with mock providers & load-test limit overrides (never production defaults)
  CATALOG_MODE=seed LLM_MODE=fake OBSERVABILITY_MODE=noop \
    RATE_LIMIT_RPM=0 DAILY_SESSION_QUOTA=0 DAILY_IP_QUOTA=0 \
    uv run --directory backend uvicorn commerce_ai.main:app --host 127.0.0.1 --port 8000

  # Terminal 2: install loadtest group locally and run smoke -> 120 req/s target
  uv sync --directory backend --group loadtest
  uv run --directory backend locust -f backend/loadtest/locustfile.py --headless -u 10 -r 5 -t 15s --host http://127.0.0.1:8000
  uv run --directory backend locust -f backend/loadtest/locustfile.py --headless -u 120 -r 20 -t 60s --host http://127.0.0.1:8000
  ```

### T-30 Minutes — Enable `SALE_MODE`
- Deploy the current immutable backend image digest with `SaleMode=true` (`SALE_MODE=true`), shortening L1/L2 catalog freshness TTL from `1800s` (30 min) to `600s` (10 min):
  - **App Runner**: `aws cloudformation deploy ... --parameter-overrides ... SaleMode=true`
  - **ECS Fargate**: `aws cloudformation deploy ... --parameter-overrides ... SaleMode=true`

### T-15 Minutes — Pre-Warm L1 Catalog Cache Inside the VPC
- Always inspect the dry-run plan first (zero network/Redis calls), then run `--execute` from inside the VPC (because ElastiCache Redis is private):
  ```bash
  # 1. Dry-run preview (local or VPC)
  uv run --directory backend python -m commerce_ai.ops.warm_cache --market all --top 20

  # 2. ECS Fargate: run inside private VPC subnets using the backend container image
  aws ecs run-task \
    --region me-central-1 \
    --cluster commerce-ai-production-cluster \
    --task-definition commerce-ai-production-backend \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[<PRIV_SUBNET_1>,<PRIV_SUBNET_2>],securityGroups=[<BACKEND_SG_ID>],assignPublicIp=DISABLED}" \
    --overrides '{"containerOverrides":[{"name":"backend","command":["python","-m","commerce_ai.ops.warm_cache","--market","all","--execute"]}]}'

  # 3. App Runner: run the same backend ECR image from a VPC-attached admin host with private Redis access
  docker run --rm --env-file /etc/commerce-ai/prod.env <BACKEND_IMAGE_URI> \
    python -m commerce_ai.ops.warm_cache --market all --execute
  ```
- **Re-Warm Cadence**: During the first hour of the sale, re-run `--execute` every `7–8 minutes` (shorter than the `600s` `SALE_MODE` effective TTL) so top-N market intents never go cold simultaneously.

### During Sale — Live Monitoring & Rollback
- Watch `OperationsDashboard` (`§9`) and SNS `AlertTopic` alarms (`LatencyP95HighAlarm`, `CacheHitRatioLowAlarm`, `DailySpendHighAlarm`, `CircuitBreakerOpenAlarm`).
- Verify startup logs in CloudWatch Logs Insights confirm `event = "distributed_lock_initialized"` with `backend = "redis"` and watch for any `Distributed catalog lock unavailable` fail-open `WARNING` spikes.
- If `RollbackTriggerLatencyAlarm` (**P95 > 4s**) or `RollbackTriggerDegradedAlarm` (**degraded rate > 10%**) fires, follow **Section 6** and **Section 10** immediately.

### Post-Sale — Revert to Normal Profile
1. Re-deploy with `SaleMode=false` (`1800s` normal TTL).
2. Revert autoscaling overrides back to the closed-beta / baseline profile (`AutoScalingMinSize=1 AutoScalingMaxSize=5 AutoScalingMaxConcurrency=100` on App Runner; `ServiceMinCapacity=1 ServiceMaxCapacity=5` on ECS).
3. Restore standard `DAILY_SPEND_CAP_USD` and review Langfuse cost/latency traces.

