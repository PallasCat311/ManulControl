#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static const char fan_node[] = "/proc/acpi/ibm/fan";

static const char *full_speed_command(void)
{
    FILE *fan = fopen(fan_node, "re");
    if (!fan) {
        perror("read thinkpad_acpi");
        return NULL;
    }
    char line[512];
    const char *command = NULL;
    while (fgets(line, sizeof line, fan)) {
        if (strncmp(line, "commands:", 9) != 0 || !strstr(line, "level <level>"))
            continue;
        if (strstr(line, "full-speed"))
            command = "level full-speed\n";
        else if (strstr(line, "disengaged"))
            command = "level disengaged\n";
    }
    fclose(fan);
    if (!command)
        fputs("Драйвер не поддерживает полные обороты.\n", stderr);
    return command;
}

int main(int argc, char **argv)
{
    const char *command;
    if (argc != 2)
        return 2;
    if (strcmp(argv[1], "auto") == 0)
        command = "level auto\n";
    else if (strcmp(argv[1], "7") == 0)
        command = "level 7\n";
    else if (strcmp(argv[1], "full-speed") == 0) {
        command = full_speed_command();
        if (!command)
            return 1;
    } else {
        return 2;
    }
    int fd = open(fan_node, O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) {
        perror("open thinkpad_acpi");
        return 1;
    }
    size_t size = strlen(command);
    ssize_t written;
    do {
        written = write(fd, command, size);
    } while (written == -1 && errno == EINTR);
    if (written != (ssize_t)size) {
        if (written >= 0)
            errno = EIO;
        perror("write thinkpad_acpi");
        close(fd);
        return 1;
    }
    if (close(fd) != 0) {
        perror("close thinkpad_acpi");
        return 1;
    }
    return 0;
}
