#include "asterisk.h"

#include <ctype.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "asterisk/logger.h"
#include "asterisk/channel.h"
#include "asterisk/file.h"
#include "asterisk/pbx.h"
#include "asterisk/utils.h"

#include "rpt_capacity.h"

#define CAPACITY_REPLY_MAX 4096
/* The optional refusal recording (raw u-law, 8 kHz). ASRPlus writes it, root
 * only, in a root-only folder; nothing here is configurable. */
#define CAPACITY_RECORDING "/var/lib/asterisk/sounds/asrplus/capacity-recording"
#define CAPACITY_RECORDING_FILE CAPACITY_RECORDING ".ulaw"

static char capacity_socket[sizeof(((struct sockaddr_un *) 0)->sun_path)];
static char capacity_generation[129];

static int capacity_rpc(const char *request, char *reply, size_t reply_size);

static int safe_value(const char *value, size_t maximum)
{
	size_t i;

	if (ast_strlen_zero(value) || strlen(value) > maximum) {
		return 0;
	}
	for (i = 0; value[i]; ++i) {
		if (!(isalnum((unsigned char) value[i]) || strchr("-_.:/@", value[i]))) {
			return 0;
		}
	}
	return 1;
}

int rpt_capacity_authenticated_identity(struct ast_channel *chan, const char *native_identity,
	int native_verified, char *ingress, size_t ingress_size, char *identity, size_t identity_size)
{
	const char *context = ast_channel_context(chan);
	const char *callsign;
	char peername[129] = "";
	char auth_method[32] = "";

	if (!strcmp(context, "allstar-public")) {
		/* This variable is accepted only in the structurally audited AppAuth
		 * context, after its response/requested-callsign equality guard. */
		callsign = pbx_builtin_getvar_helper(chan, "CALLSIGN");
		if (!safe_value(callsign, 128)) {
			return 0;
		}
		ast_copy_string(ingress, "public", ingress_size);
		ast_copy_string(identity, callsign, identity_size);
		return 1;
	}
	if (!strcmp(context, "iaxrpt") || !strcmp(context, "iax-client")) {
		/* CHANNEL(peername) and CHANNEL(auth_method) are supplied by chan_iax2,
		 * not caller ID.  Unknown authentication methods fail closed. */
		if (ast_func_read(chan, "CHANNEL(peername)", peername, sizeof(peername))
			|| ast_func_read(chan, "CHANNEL(auth_method)", auth_method, sizeof(auth_method))
			|| strcmp(auth_method, "MD5") || !safe_value(peername, 128)) {
			return 0;
		}
		ast_copy_string(ingress, context, ingress_size);
		ast_copy_string(identity, peername, identity_size);
		return 1;
	}
	if (!strcmp(context, "allstar-sys")) {
		/* The stock ASL3 system account authenticates by RSA, but no station
		 * binding exists. Classify as ordinary using the scoped account
		 * identity, never a claimed station. */
		const char *method = "RSA";
		int written;
		if (strcasecmp(ast_channel_tech(chan)->type, "IAX2")
			|| ast_func_read(chan, "CHANNEL(peername)", peername, sizeof(peername))
			|| ast_func_read(chan, "CHANNEL(auth_method)", auth_method, sizeof(auth_method))
			|| strcmp(auth_method, method) || !safe_value(peername, 100)) {
			return 0;
		}
		written = snprintf(identity, identity_size, "%s:%s", context, peername);
		if (written < 0 || (size_t) written >= identity_size) {
			return 0;
		}
		ast_copy_string(ingress, "system-iax", ingress_size);
		return 1;
	}
	if (!native_verified || !safe_value(native_identity, 128)) {
		return 0;
	}
	ast_copy_string(ingress, "native", ingress_size);
	ast_copy_string(identity, native_identity, identity_size);
	return 1;
}

int rpt_capacity_configure(const char *socket_path)
{
	char request[512];
	char reply[CAPACITY_REPLY_MAX];
	struct timespec now;
	int written;

	capacity_socket[0] = '\0';
	capacity_generation[0] = '\0';
	if (ast_strlen_zero(socket_path)) {
		return 0;
	}
	if (socket_path[0] != '/' || strlen(socket_path) >= sizeof(capacity_socket)) {
		ast_log(LOG_ERROR, "capacity_socket must be an absolute Unix socket path\n");
		return -1;
	}
	if (clock_gettime(CLOCK_BOOTTIME, &now)) {
		ast_log(LOG_ERROR, "Unable to create capacity runtime generation: %s\n", strerror(errno));
		return -1;
	}
	snprintf(capacity_generation, sizeof(capacity_generation), "%ld-%lld-%ld", (long) getpid(),
		(long long) now.tv_sec, now.tv_nsec);
	ast_copy_string(capacity_socket, socket_path, sizeof(capacity_socket));
	written = snprintf(request, sizeof(request),
		"{\"complete\":true,\"observed_channels\":[],\"operation\":\"reconcile\",\"runtime_generation\":\"%s\"}",
		capacity_generation);
	if (written < 0 || (size_t) written >= sizeof(request)
		|| capacity_rpc(request, reply, sizeof(reply)) != 1 || !strstr(reply, "\"ok\":true")) {
		ast_log(LOG_ERROR, "Capacity runtime reconciliation failed\n");
		capacity_socket[0] = '\0';
		capacity_generation[0] = '\0';
		return -1;
	}
	return 0;
}

int rpt_capacity_config_matches(const char *socket_path)
{
	return ast_strlen_zero(socket_path) ? ast_strlen_zero(capacity_socket) : !strcmp(socket_path, capacity_socket);
}

static int capacity_rpc(const char *request, char *reply, size_t reply_size)
{
	struct sockaddr_un address = { .sun_family = AF_UNIX };
	struct timeval timeout = { .tv_sec = 2 };
	ssize_t received;
	ssize_t sent;
	int fd;

	if (ast_strlen_zero(capacity_socket)) {
		return 0;
	}
	fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
	if (fd < 0) {
		return -1;
	}
	setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));
	setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
	ast_copy_string(address.sun_path, capacity_socket, sizeof(address.sun_path));
	if (connect(fd, (struct sockaddr *) &address, sizeof(address))) {
		close(fd);
		return -1;
	}
	sent = send(fd, request, strlen(request), MSG_NOSIGNAL);
	if (sent < 0 || (size_t) sent != strlen(request)) {
		close(fd);
		return -1;
	}
	received = recv(fd, reply, reply_size - 1, MSG_TRUNC);
	close(fd);
	if (received <= 0 || (size_t) received >= reply_size) {
		return -1;
	}
	reply[received] = '\0';
	if (reply[0] != '{' || reply[received - 1] != '}') {
		return -1;
	}
	return 1;
}

enum rpt_capacity_result rpt_capacity_reserve(struct rpt_capacity_reservation *reservation,
	const char *channel_id, const char *ingress, const char *identity, const char *replace_channel_id)
{
	char request[2048];
	char reply[CAPACITY_REPLY_MAX];
	int written;

	memset(reservation, 0, sizeof(*reservation));
	if (ast_strlen_zero(capacity_socket)) {
		return RPT_CAPACITY_DISABLED;
	}
	if (!safe_value(channel_id, 128) || !safe_value(ingress, 64) || !safe_value(identity, 128)
		|| (!ast_strlen_zero(replace_channel_id) && !safe_value(replace_channel_id, 256))) {
		return RPT_CAPACITY_DENY;
	}
	if (ast_strlen_zero(replace_channel_id)) {
		written = snprintf(request, sizeof(request),
			"{\"channel_id\":\"%s\",\"identity\":\"%s\",\"identity_verified\":true,\"ingress\":\"%s\","
			"\"operation\":\"reserve\",\"runtime_generation\":\"%s\",\"token\":\"%s\"}",
			channel_id, identity, ingress, capacity_generation, channel_id);
	} else {
		written = snprintf(request, sizeof(request),
			"{\"channel_id\":\"%s\",\"identity\":\"%s\",\"identity_verified\":true,\"ingress\":\"%s\","
			"\"operation\":\"reserve\",\"replace_channel_id\":\"%s\",\"runtime_generation\":\"%s\",\"token\":\"%s\"}",
			channel_id, identity, ingress, replace_channel_id, capacity_generation, channel_id);
	}
	if (written < 0 || (size_t) written >= sizeof(request)) {
		return RPT_CAPACITY_DENY;
	}
	if (capacity_rpc(request, reply, sizeof(reply)) != 1) {
		/* The service may have committed the reservation before the reply was
		 * lost. The token is this channel's unique id, so releasing it cannot
		 * free another caller's slot. */
		reservation->active = 1;
		ast_copy_string(reservation->channel_id, channel_id, sizeof(reservation->channel_id));
		ast_copy_string(reservation->generation, capacity_generation, sizeof(reservation->generation));
		ast_copy_string(reservation->token, channel_id, sizeof(reservation->token));
		rpt_capacity_release(reservation);
		return RPT_CAPACITY_DENY;
	}
	if (!strstr(reply, "\"ok\":true")) {
		return strstr(reply, "\"reason\":\"capacity\"") ? RPT_CAPACITY_FULL : RPT_CAPACITY_DENY;
	}
	reservation->active = 1;
	ast_copy_string(reservation->channel_id, channel_id, sizeof(reservation->channel_id));
	ast_copy_string(reservation->generation, capacity_generation, sizeof(reservation->generation));
	ast_copy_string(reservation->token, channel_id, sizeof(reservation->token));
	return RPT_CAPACITY_ADMIT;
}

/* A release whose request never produced a reply may not have been applied.
 * The service answers one request at a time, so a burst of teardowns (net end,
 * upstream loss) can exceed one RPC timeout. Retry only transport failures: any
 * reply means the service processed the exact token, so a later "ok":false
 * only means it is already gone. Bounded at about 30 seconds per channel. */
#define CAPACITY_RELEASE_ATTEMPTS 10

static int capacity_transition(const struct rpt_capacity_reservation *reservation, const char *operation)
{
	char request[1024];
	char reply[CAPACITY_REPLY_MAX];
	int written;
	int attempts;
	int rpc;

	if (!reservation->active) {
		return 1;
	}
	written = snprintf(request, sizeof(request),
		"{\"channel_id\":\"%s\",\"operation\":\"%s\",\"runtime_generation\":\"%s\",\"token\":\"%s\"}",
		reservation->channel_id, operation, reservation->generation, reservation->token);
	if (written <= 0 || (size_t) written >= sizeof(request)) {
		return 0;
	}
	attempts = strcmp(operation, "release") ? 1 : CAPACITY_RELEASE_ATTEMPTS;
	while (attempts-- > 0) {
		rpc = capacity_rpc(request, reply, sizeof(reply));
		if (rpc == 1) {
			return strstr(reply, "\"ok\":true") != NULL || strcmp(operation, "release") == 0;
		}
		if (attempts > 0) {
			usleep(250000);
		}
	}
	return 0;
}

int rpt_capacity_establish(const struct rpt_capacity_reservation *reservation)
{
	return capacity_transition(reservation, "establish");
}

int rpt_capacity_release(struct rpt_capacity_reservation *reservation)
{
	int result = capacity_transition(reservation, "release");

	reservation->active = 0;
	return result;
}

/* Periodic complete inventory. Every live Asterisk channel id is published, so
 * any established reservation whose channel no longer exists (a release lost to
 * a service restart or outage) is returned to the pool within a minute. Pending
 * reservations are never released by the service, and a channel exists before
 * it can reserve, so this cannot free a slot that is still being set up. The
 * inventory operation never fences: the service refuses it unless this is the
 * last reconciled runtime, so a stray older Asterisk cannot free live slots. */
#define CAPACITY_RECONCILE_SECONDS 60
#define CAPACITY_INVENTORY_MAX 15000

static int capacity_id_compare(const void *a, const void *b)
{
	return strcmp(*(char *const *) a, *(char *const *) b);
}

void rpt_capacity_periodic_reconcile(void)
{
	static struct timespec last;
	static int due = 1;
	struct timespec now;
	struct ast_channel_iterator *iterator;
	struct ast_channel *chan;
	struct ast_str *request = NULL;
	char reply[CAPACITY_REPLY_MAX] = "";
	char **ids = NULL;
	char **grown;
	const char *released;
	size_t count = 0, allocated = 0, i;
	int first = 1;
	int ok = 1;

	if (ast_strlen_zero(capacity_socket) || clock_gettime(CLOCK_MONOTONIC, &now)) {
		return;
	}
	if (!due && now.tv_sec - last.tv_sec < CAPACITY_RECONCILE_SECONDS) {
		return;
	}
	last = now;
	due = 0;
	iterator = ast_channel_iterator_all_new();
	if (!iterator) {
		return;
	}
	while ((chan = ast_channel_iterator_next(iterator))) {
		if (ok && count == allocated) {
			allocated = allocated ? allocated * 2 : 64;
			grown = ast_realloc(ids, allocated * sizeof(*ids));
			if (grown) {
				ids = grown;
			} else {
				ok = 0;
			}
		}
		if (ok) {
			ids[count] = ast_strdup(ast_channel_uniqueid(chan));
			if (!ids[count] || !safe_value(ids[count], 256)) {
				ast_free(ids[count]);
				ok = 0;
			} else {
				count++;
			}
		}
		ast_channel_unref(chan);
	}
	ast_channel_iterator_destroy(iterator);
	if (ok) {
		qsort(ids, count, sizeof(*ids), capacity_id_compare);
		request = ast_str_create(1024);
		ok = request != NULL;
	}
	if (ok) {
		ast_str_set(&request, 0, "{\"observed_channels\":[");
		for (i = 0; i < count; i++) {
			if (i && !strcmp(ids[i], ids[i - 1])) {
				continue;
			}
			ast_str_append(&request, 0, "%s\"%s\"", first ? "" : ",", ids[i]);
			first = 0;
		}
		ast_str_append(&request, 0, "],\"operation\":\"inventory\",\"runtime_generation\":\"%s\"}",
			capacity_generation);
		ok = ast_str_strlen(request) < CAPACITY_INVENTORY_MAX;
	}
	/* An incomplete inventory must never be sent as complete. */
	if (!ok) {
		ast_log(LOG_WARNING, "Capacity inventory unavailable; periodic reconciliation skipped\n");
	} else if (capacity_rpc(ast_str_buffer(request), reply, sizeof(reply)) != 1 || !strstr(reply, "\"ok\":true")) {
		ast_log(LOG_WARNING, "Capacity inventory refused or failed%s; will retry\n",
			strstr(reply, "stale_generation") ? " (another Asterisk runtime owns the ledger)" : "");
		due = 1;
	} else if ((released = strstr(reply, "\"released\":")) && atoi(released + 11) > 0) {
		ast_log(LOG_NOTICE, "Capacity reconciliation released %d stale admission(s)\n", atoi(released + 11));
	}
	for (i = 0; i < count; i++) {
		ast_free(ids[i]);
	}
	ast_free(ids);
	ast_free(request);
}

/*
 * A caller was refused because the node is full. When the network turned the
 * recording on, play it once. Returns 1 when it was played (the caller must
 * then hang up, never enter the conference), 0 for a silent refusal.
 * Only a regular file owned by root that no one else can write is played.
 */
int rpt_capacity_refuse(struct ast_channel *chan)
{
	struct stat file, folder;
	char path[] = CAPACITY_RECORDING_FILE;
	char *slash;

	if (lstat(CAPACITY_RECORDING_FILE, &file) || !S_ISREG(file.st_mode) || file.st_uid != 0
		|| (file.st_mode & (S_IWGRP | S_IWOTH)) || file.st_size < 800 || file.st_size > 400000) {
		return 0;
	}
	slash = strrchr(path, '/');
	*slash = '\0';
	if (lstat(path, &folder) || !S_ISDIR(folder.st_mode) || folder.st_uid != 0
		|| (folder.st_mode & (S_IWGRP | S_IWOTH))) {
		return 0;
	}
	if (ast_channel_state(chan) != AST_STATE_UP && ast_answer(chan)) {
		return 0;
	}
	if (ast_streamfile(chan, CAPACITY_RECORDING, ast_channel_language(chan))) {
		ast_log(LOG_WARNING, "Capacity refusal recording could not be started\n");
		return 0;
	}
	ast_log(LOG_NOTICE, "Capacity refusal recording played to %s\n", ast_channel_name(chan));
	ast_waitstream(chan, "");
	ast_stopstream(chan);
	return 1;
}
