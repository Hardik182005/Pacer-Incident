"""Monthly AWS cost model for the pacer stack (REPORT.md section 4, "Cost").

    python docs/cost_model.py

USD, region ap-south-1 (Mumbai), on-demand, 730 hours per month, no free tier
applied, no tax. Prices were read from the public AWS Price List offer files
(pricing.us-east-1.amazonaws.com/offers/v1.0/aws/<service>/current/ap-south-1/index.json)
on 2026-11-28 12:06 IST, except where marked EST (not in the files read; take the
value from the public pricing page before relying on it).
Telephony/SIP, voice AI/model and staffing costs are excluded.
Rupee totals use an assumed FX rate (INR_PER_USD below), not a quoted market rate.

Assumptions that move the result: one SQS long-poll consumer per task (receive up to 10
messages, 20 s wait, so 3 polls per minute per task), not one poller per worker; send +
receive + delete per dial, with retries and visibility extensions ignored; ~10 KB of vendor
API traffic per dial, all counted as data out to the internet; ~200 bytes per log line.
"""
H = 730
INR_PER_USD = 85.0   # assumption for the rupee figure; change to the rate on the day

P = {  # USD, ap-south-1, read 2026-11-28
    "fargate_arm_vcpu_h": 0.02383, "fargate_arm_gb_h": 0.00261,
    "rds_t4g_small_maz_h": 0.084, "rds_m7g_large_maz_h": 0.479, "rds_r7g_large_maz_h": 0.544,
    "rds_gp3_maz_gb_mo": 0.262, "rds_backup_gb_mo": 0.095,
    "sqs_std_per_m": 0.40,
    "cw_logs_ingest_gb": 0.67, "cw_logs_store_gb_mo": 0.03, "cw_metric_mo": 0.30, "cw_alarm_metric_mo": 0.10,
    "secret_mo": 0.40, "kms_key_mo": 1.00, "kms_per_10k": 0.03,
    "vpce_h": 0.013, "vpce_gb": 0.01, "ipv4_h": 0.005,
    "dt_to_hyderabad_gb": 0.086, "dt_out_internet_gb": 0.1093,
    "nat_h_EST": 0.056, "nat_gb_EST": 0.056, "ecr_gb_mo_EST": 0.10,
}


def scenario(name, dials_day, tasks, vcpu, gb, rds_h, db_gb, backup_gb, metrics, alarm_metrics,
             secrets, kms_keys, nat_gws, endpoints, dr_gb, days=30):
    dials = dials_day * days
    sqs_req = dials * 3 + tasks * 3 * 60 * 24 * days          # send+receive+delete per dial, plus empty long polls
    log_gb = (dials * 2 * 200 + tasks * 1440 * days * 1500) / 1e9 + 0.1 * max(1, dials_day / 50_000)
    vendor_gb = dials * 10_000 / 1e9                          # ~10 KB of vendor API traffic per dial
    rows = [
        ("Fargate ARM vCPU", tasks * vcpu * H, "vCPU-h", P["fargate_arm_vcpu_h"]),
        ("Fargate ARM memory", tasks * gb * H, "GB-h", P["fargate_arm_gb_h"]),
        ("RDS Postgres Multi-AZ instance", H, "h", rds_h),
        ("RDS gp3 Multi-AZ storage", db_gb, "GB-mo", P["rds_gp3_maz_gb_mo"]),
        ("RDS backup beyond 100% of storage", backup_gb, "GB-mo", P["rds_backup_gb_mo"]),
        ("SQS standard requests", sqs_req / 1e6, "M req", P["sqs_std_per_m"]),
        ("CloudWatch Logs ingestion", log_gb, "GB", P["cw_logs_ingest_gb"]),
        ("CloudWatch Logs storage (30 d)", log_gb, "GB-mo", P["cw_logs_store_gb_mo"]),
        ("CloudWatch custom metrics (EMF)", metrics, "metrics", P["cw_metric_mo"]),
        ("CloudWatch alarm metrics", alarm_metrics, "alarm-metrics", P["cw_alarm_metric_mo"]),
        ("Secrets Manager secrets", secrets, "secrets", P["secret_mo"]),
        ("KMS customer keys", kms_keys, "keys", P["kms_key_mo"]),
        ("KMS requests", dials / 10 / 1e4, "10k req", P["kms_per_10k"]),
        ("NAT gateway hours (EST)", nat_gws * H, "h", P["nat_h_EST"]),
        ("NAT data processed (EST)", vendor_gb + 2, "GB", P["nat_gb_EST"]),
        ("Public IPv4 (NAT EIPs)", nat_gws * H, "h", P["ipv4_h"]),
        ("Interface endpoints (x2 AZ)", endpoints * 2 * H, "endpoint-h", P["vpce_h"]),
        ("Interface endpoint data (logs, SQS, secrets)", (log_gb + 1) if endpoints else 0, "GB", P["vpce_gb"]),
        ("Data out to internet (vendor API)", vendor_gb, "GB", P["dt_out_internet_gb"]),
        ("DR: snapshot copy to Hyderabad", dr_gb, "GB", P["dt_to_hyderabad_gb"]),
        ("DR: snapshot storage in Hyderabad (EST = Mumbai rate)", dr_gb, "GB-mo", P["rds_backup_gb_mo"]),
        ("ECR image storage (EST)", 0.2, "GB-mo", P["ecr_gb_mo_EST"]),
    ]
    total = 0.0
    print(f"\n## {name}: {dials_day:,} dials/day x {days} days, {tasks} tasks")
    print(f"| item | quantity | unit | USD/unit | USD/month |\n|---|---:|---|---:|---:|")
    for item, q, unit, price in rows:
        cost = q * price
        total += cost
        print(f"| {item} | {q:,.2f} | {unit} | {price:g} | {cost:,.2f} |")
    print(f"| **total** | | | | **{total:,.2f}** (INR {total * INR_PER_USD:,.0f}) |")
    return total


if __name__ == "__main__":
    base_today = scenario("Today, one lender (base)", 11_600, tasks=2, vcpu=0.25, gb=0.5,
                          rds_h=P["rds_t4g_small_maz_h"], db_gb=20, backup_gb=0, metrics=20, alarm_metrics=11,
                          secrets=3, kms_keys=1, nat_gws=2, endpoints=0, dr_gb=20)
    base_target = scenario("Target, 50 lenders, 500,000 dials/day (base)", 500_000, tasks=20, vcpu=0.5, gb=1,
                           rds_h=P["rds_m7g_large_maz_h"], db_gb=100, backup_gb=50, metrics=450, alarm_metrics=391,
                           secrets=10, kms_keys=51, nat_gws=2, endpoints=6, dr_gb=100)
    high_target = scenario("Target, high (r7g.large, 2x tasks, per-trunk metrics)", 500_000, tasks=40, vcpu=0.5, gb=1,
                           rds_h=P["rds_r7g_large_maz_h"], db_gb=200, backup_gb=200, metrics=860, alarm_metrics=391,
                           secrets=10, kms_keys=51, nat_gws=3, endpoints=6, dr_gb=200)
    print(f"\nsummary: today {base_today:,.0f}; target base {base_target:,.0f}; target high {high_target:,.0f} USD/month")
    print(f"at INR {INR_PER_USD:g}/USD: today {base_today * INR_PER_USD:,.0f}; target base {base_target * INR_PER_USD:,.0f};"
          f" target high {high_target * INR_PER_USD:,.0f} INR/month")
