#pragma once
#include <direct.h>
#include <io.h>
#define F_OK 0
#define mkdir(path, ...) _mkdir(path)
