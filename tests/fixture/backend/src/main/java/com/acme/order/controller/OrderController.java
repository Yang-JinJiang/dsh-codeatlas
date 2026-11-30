package com.acme.order.controller;

import com.acme.order.service.OrderService;
import com.acme.order.service.StockService;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/order")
public class OrderController {

    @Autowired
    private OrderService orderService;

    @Autowired
    private StockService stockService;

    @PostMapping("/create")
    public Object create(@RequestBody Object dto) {
        Object result = orderService.createOrder(dto);
        return result;
    }

    @GetMapping("/detail")
    public Object detail(@RequestParam("id") Long id) {
        return orderService.findDetail(id);
    }

    @PostMapping("/cancel")
    public Object cancel(@RequestParam("id") Long id) {
        orderService.cancel(id);
        stockService.release(id);
        return "ok";
    }
}
