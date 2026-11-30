package com.acme.user.controller;

import com.acme.user.service.UserService;
import org.springframework.web.bind.annotation.*;
import java.util.List;

@RestController
@RequestMapping("/api/user/v1")
public class UserController {

    private final UserService userService;

    public UserController(UserService userService) {
        this.userService = userService;
    }

    @GetMapping("/list")
    public List<Object> list(@RequestParam(value = "page", defaultValue = "1") Integer page) {
        return userService.page(page, 20);
    }

    @GetMapping("/{id}")
    public Object detail(@PathVariable("id") Long id) {
        Object u = userService.findById(id);
        return u;
    }

    @PostMapping({"/create", "/add"})
    public Object create(@RequestBody Object dto) {
        return userService.save(dto);
    }
}
