#include "local_plaza_join.h"
#include "native_network.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
int main(int argc, char **argv) {
    if (!HG_NetUseLocal()) { fputs("Use HEARTGOLD_WFC_BACKEND=local\n",stderr); return 3; }
    if (argc==2 && !strcmp(argv[1],"--casesignal")) {
        unsetenv("HEARTGOLD_CASESIGNAL");
        if (HG_LocalPlazaCaseSignalMessage(1,34)) return 2;
        setenv("HEARTGOLD_CASESIGNAL","0",1);
        if (HG_LocalPlazaCaseSignalMessage(1,19)) return 2;
        setenv("HEARTGOLD_CASESIGNAL","1",1);
        if (HG_LocalPlazaCaseSignalMessage(0,19) || HG_LocalPlazaCaseSignalMessage(1,18)) return 2;
        const char *label=HG_LocalPlazaCaseSignalMessage(1,34);
        const char *response=HG_LocalPlazaCaseSignalMessage(1,19);
        if (!label || strcmp(label,"CaseSignal") || !response || !strstr(response,"browser")) return 2;
        puts("CaseSignal native counter trigger passed.");
        return 0;
    }
    HG_LocalPlazaJoinReset();
    for (int attempt=0;attempt<1900;attempt++) {
        int status=HG_LocalPlazaJoinPoll();
        if (status) {
            puts(status>0 ? "CaseSignal join authorized; lobby admission remains separate." : "CaseSignal join denied.");
            return status>0 ? 0 : 2;
        }
        usleep(100000);
    }
    fputs("Local join authorization timed out\n",stderr); return 4;
}
