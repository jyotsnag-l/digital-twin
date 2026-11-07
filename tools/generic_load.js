// Steady, evenly spaced load against any HTTP endpoint.
//   k6 run -e URL=http://localhost:3000/api/items -e RATE=10 -e DURATION=60s tools/generic_load.js
// Optional: -e METHOD=POST -e BODY='{"a":1}'
import http from 'k6/http';

export const options = {
    scenarios: {
        load: {
            executor: 'constant-arrival-rate',
            rate: Number(__ENV.RATE || 10),
            timeUnit: '1s',
            duration: __ENV.DURATION || '60s',
            preAllocatedVUs: 50,
            maxVUs: 300,
        },
    },
    summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)'],
};

export function setup() {
    if (!__ENV.URL) throw new Error('Pass the endpoint: -e URL=http://localhost:3000/your/path');
}

export default function () {
    http.request(__ENV.METHOD || 'GET', __ENV.URL, __ENV.BODY || null, { headers: { 'Content-Type': 'application/json' } });
}
