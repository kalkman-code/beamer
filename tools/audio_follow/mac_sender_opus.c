#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct {
    void *library;
    void *encoder;
    int (*encode)(void *, const int16_t *, int, unsigned char *, int32_t);
    void (*destroy)(void *);
    int (*bandwidth)(const unsigned char *);
    int (*channels)(const unsigned char *);
    int (*samples)(const unsigned char *, int32_t, int32_t);
    int last_bandwidth, last_channels, last_samples, last_bitrate;
} BeamerOpus;

void beamer_opus_close(BeamerOpus *opus) {
    if (!opus) return;
    if (opus->encoder) opus->destroy(opus->encoder);
    if (opus->library) dlclose(opus->library);
    free(opus);
}

BeamerOpus *beamer_opus_open(const char *path) {
    BeamerOpus *opus = calloc(1, sizeof(*opus));
    if (!opus) return NULL;
    opus->library = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!opus->library) { beamer_opus_close(opus); return NULL; }
    void *(*create)(int, int, int, int *) = dlsym(opus->library, "opus_encoder_create");
    int (*ctl)(void *, int, ...) = dlsym(opus->library, "opus_encoder_ctl");
    opus->encode = dlsym(opus->library, "opus_encode");
    opus->destroy = dlsym(opus->library, "opus_encoder_destroy");
    opus->bandwidth = dlsym(opus->library, "opus_packet_get_bandwidth");
    opus->channels = dlsym(opus->library, "opus_packet_get_nb_channels");
    opus->samples = dlsym(opus->library, "opus_packet_get_nb_samples");
    if (!create || !ctl || !opus->encode || !opus->destroy ||
        !opus->bandwidth || !opus->channels || !opus->samples) {
        beamer_opus_close(opus);
        return NULL;
    }
    int error = 0;
    opus->encoder = create(48000, 2, 2051, &error);
    // C owns the variadic call: Apple Silicon passes these arguments differently from fixed ones.
    if (!opus->encoder || error || ctl(opus->encoder, 4002, 96000) < 0 ||
        ctl(opus->encoder, 4006, 0) < 0 || ctl(opus->encoder, 4010, 5) < 0) {
        beamer_opus_close(opus);
        return NULL;
    }
    return opus;
}

int beamer_opus_encode(BeamerOpus *opus, const int16_t *pcm, unsigned char *output, int capacity) {
    int length = opus->encode(opus->encoder, pcm, 480, output, capacity);
    if (length > 0) {
        int bandwidth = opus->bandwidth(output), channels = opus->channels(output);
        int samples = opus->samples(output, length, 48000);
        if (samples <= 0) return samples;
        int bitrate = length * 8 * 48000 / samples;
        if (bandwidth != opus->last_bandwidth || channels != opus->last_channels ||
            samples != opus->last_samples || bitrate != opus->last_bitrate) {
            fprintf(stderr, "{\"audio_settings\":[48000,2,%d,%d,%d,%d]}\n",
                    bitrate, bandwidth, samples, channels);
            opus->last_bandwidth = bandwidth; opus->last_channels = channels;
            opus->last_samples = samples; opus->last_bitrate = bitrate;
        }
    }
    return length;
}
