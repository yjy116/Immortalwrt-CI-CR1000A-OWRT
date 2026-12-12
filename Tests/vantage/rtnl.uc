// Reject the slow hardware dump while testing the real plugin against sysfs fixtures.
'use strict';
const C = {
	RTM_GETNEIGH: 30, NLM_F_DUMP: 0x300, AF_BRIDGE: 7, AF_INET: 2, AF_INET6: 10,
	NUD_REACHABLE: 2, NUD_STALE: 4, NUD_DELAY: 8, NUD_PROBE: 16,
	NUD_NOARP: 64, NUD_PERMANENT: 128, NTF_SELF: 2
};
function request(op, flags, query) {
	if (op != C.RTM_GETNEIGH || flags != C.NLM_F_DUMP ||
	    !(query?.family in [ C.AF_INET, C.AF_INET6 ]))
		die('Regression: dashboard requested a hardware FDB dump or unexpected netlink query');
	return [{ lladdr: '02:00:5e:00:53:42', dev: 'eth0', state: C.NUD_REACHABLE,
		cacheinfo: { confirmed: query.family == C.AF_INET ? 400 : 200 } }];
}
export { request, C as 'const' };
