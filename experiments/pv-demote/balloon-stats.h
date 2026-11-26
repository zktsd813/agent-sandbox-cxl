/* SPDX-License-Identifier: GPL-2.0 */
#ifndef BALLOON_STATS_H
#define BALLOON_STATS_H

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#define BALLOON_DIR "/sys/kernel/mm/pv_balloon/"

enum balloon_counter {
	BAL_INFLATE_CALLS, BAL_INFLATE_PAGES, BAL_INFLATE_NS, BAL_INFLATE_FAILURES,
	BAL_DEFLATE_CALLS, BAL_DEFLATE_PAGES, BAL_DEFLATE_NS, BAL_DISCARD_REQUESTS,
	BAL_DISCARD_BYTES, BAL_STATUS1, BAL_STATUS2, BAL_DISCARD_TRANSPORT_ERRORS,
	BAL_DISCARD_HOST_NS, BAL_SYNC_REQUESTS, BAL_SYNC_ERRORS, BAL_PRE_DEFLATE,
	BAL_POST_INFLATE, BAL_PROMOTION_NOSPACE, BAL_SHRINKER_DEFLATE, BAL_OOM_DEFLATE,
	BAL_WATERMARK_STOPS, BAL_COUNTERS
};

struct balloon_node_stats {
	unsigned long long held, returned, pending, target, last_sync_target;
};

struct balloon_snapshot {
	unsigned long long counters[BAL_COUNTERS];
	int nr_counters;
	struct balloon_node_stats *nodes;
	size_t count;
};

/* Pass a zero-initialized snapshot. The caller owns nodes across reads. */
static int read_balloon_stats(struct balloon_snapshot *s)
{
	FILE *file = fopen(BALLOON_DIR "stats", "r");
	struct balloon_node_stats node;
	size_t n = 0;
	int fields;

	if (!file)
		return -1;
	/* The pressure knob and the three additional counters arrived together. */
	if (!s->nr_counters)
		s->nr_counters = access(BALLOON_DIR "pressure_hold_ms", F_OK) == 0 ?
				 BAL_COUNTERS : BAL_PROMOTION_NOSPACE + 1;
	for (int i = 0; i < s->nr_counters; i++)
		if (fscanf(file, "%llu", &s->counters[i]) != 1)
			goto invalid;
	while ((fields = fscanf(file, "%llu%llu%llu%llu%llu", &node.held, &node.returned,
				&node.pending, &node.target, &node.last_sync_target)) == 5) {
		if (node.returned > node.held || node.pending != node.held - node.returned)
			goto invalid;
		if (n >= s->count) {
			void *p = reallocarray(s->nodes, n + 1, sizeof(node));

			if (!p) {
				fclose(file);
				return -1;
			}
			s->nodes = p;
		}
		s->nodes[n++] = node;
	}
	if (fields != EOF || ferror(file) || !n)
		goto invalid;
	s->count = n;
	return fclose(file);
invalid:
	fclose(file);
	errno = EPROTO;
	return -1;
}
#endif
