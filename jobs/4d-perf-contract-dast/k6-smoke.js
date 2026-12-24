import http from 'k6/http';
import { check, sleep } from 'k6';

export const options = {
  vus: 5,
  duration: '15s',
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<100'],
  },
};

const BASE = __ENV.TARGET_URL || 'http://localhost:8080';

export default function () {
  const res = http.get(`${BASE}/api/v1/quote?amount=100&tier=gold`);
  check(res, {
    'status is 200': (r) => r.status === 200,
    'discount is 15': (r) => JSON.parse(r.body).discount === 15,
    'total is 85': (r) => JSON.parse(r.body).total === 85,
  });
  sleep(0.2);
}
