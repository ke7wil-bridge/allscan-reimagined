#ifndef RPT_CAPACITY_H
#define RPT_CAPACITY_H

#include <stddef.h>

struct ast_channel;

enum rpt_capacity_result {
	RPT_CAPACITY_DENY = -1,
	RPT_CAPACITY_DISABLED = 0,
	RPT_CAPACITY_ADMIT = 1,
	RPT_CAPACITY_FULL = 2,
};

struct rpt_capacity_reservation {
	int active;
	char channel_id[257];
	char generation[129];
	char token[129];
};

int rpt_capacity_configure(const char *socket_path);
int rpt_capacity_config_matches(const char *socket_path);
int rpt_capacity_authenticated_identity(struct ast_channel *chan, const char *native_identity,
	int native_verified, char *ingress, size_t ingress_size, char *identity, size_t identity_size);
enum rpt_capacity_result rpt_capacity_reserve(struct rpt_capacity_reservation *reservation,
	const char *channel_id, const char *ingress, const char *identity, const char *replace_channel_id);
int rpt_capacity_establish(const struct rpt_capacity_reservation *reservation);
int rpt_capacity_release(struct rpt_capacity_reservation *reservation);
void rpt_capacity_periodic_reconcile(void);
int rpt_capacity_refuse(struct ast_channel *chan);

#endif
