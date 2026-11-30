// k6 load test used as an SLO gate: exits non-zero if the service misses its SLOs.
//   k6 run loadtest/checkout-slo.js                       (defaults to localhost:8080)
//   k6 run -e BASE_URL=http://host:port -e RATE=50 loadtest/checkout-slo.js
import http from 'k6/http';
import { check } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://localhost:8080';
const RATE = Number(__ENV.RATE || 30);          // requests per second
const DURATION = __ENV.DURATION || '1m';

export const options = {
  scenarios: {
    checkout: {
      // Constant arrival rate: load does not drop when the service slows down,
      // which is what real users do and what exposes queueing.
      executor: 'constant-arrival-rate',
      rate: RATE,
      timeUnit: '1s',
      duration: DURATION,
      preAllocatedVUs: 20,
      maxVUs: 200,
    },
  },
  thresholds: {
    // Mirrors the SLOs in README.md
    'http_req_failed{type:checkout}': ['rate<0.005'],
    'http_req_duration{type:checkout}': ['p(99)<150'],
  },
};

export default function () {
  const upi = Math.random() < 0.75;
  const res = http.post(
    `${BASE_URL}/api/checkout`,
    JSON.stringify({
      amount_inr: Math.round(100 + Math.random() * 4900),
      rail: upi ? 'UPI' : 'CARD',
      promo_applied: Math.random() < 0.5,
      merchant_id: `MERCH_${Math.floor(Math.random() * 50)}`,
    }),
    { headers: { 'Content-Type': 'application/json' }, tags: { type: 'checkout' } },
  );
  check(res, { 'status is 200': (r) => r.status === 200 });
}
